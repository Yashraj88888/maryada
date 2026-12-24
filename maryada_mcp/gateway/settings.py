import base64
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError

from maryada_mcp.adapters.signing import JWSVerifier, SigningKey
from maryada_mcp.core.policy_ir import (
    MANIFEST_VERSION,
    Contract,
    ErrorCode,
    Identifier,
    PolicyError,
    SessionBinding,
    ToolName,
)


def base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unbase64url(token: str) -> bytes:
    return base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)


def required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ValueError(f"missing {name}")
    return value


class KeySpec(Contract):
    kid: Identifier
    institution: Identifier
    role: Literal["aa", "fiu"]
    pem_path: str


class Settings:
    def __init__(self) -> None:
        self.db = Path(os.environ.get("MARYADA_DB", ".maryada/state.sqlite3"))
        self.operator_token = required("MARYADA_OPERATOR_TOKEN")
        if not 32 <= len(self.operator_token) <= 128 or not self.operator_token.isascii():
            raise ValueError("operator credential is too short")
        self.ingress_token = os.environ.get("MARYADA_INGRESS_TOKEN", "")
        if self.ingress_token and (
            not 32 <= len(self.ingress_token) <= 128
            or not self.ingress_token.isascii()
            or self.ingress_token == self.operator_token
        ):
            raise ValueError("use a separate ingestion credential")
        self.encryption_key = required("MARYADA_ENCRYPTION_KEY").encode()
        Fernet(self.encryption_key)
        self.receipt_key = unbase64url(required("MARYADA_RECEIPT_KEY"))
        self.session_key = unbase64url(required("MARYADA_SESSION_KEY"))
        if (
            len(self.receipt_key) != 32
            or len(self.session_key) != 32
            or len({self.receipt_key, self.session_key, unbase64url(self.encryption_key.decode())})
            != 3
        ):
            raise ValueError("separate 256-bit keys are required")
        self.session_box = Fernet(
            base64.urlsafe_b64encode(
                hmac.digest(self.session_key, b"maryada-opaque-session-v2", "sha256")
            )
        )
        self.bind = os.environ.get("MARYADA_BIND", "127.0.0.1")
        self.port = int(os.environ.get("MARYADA_PORT", "8000"))
        self.hosts = os.environ.get("MARYADA_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*").split(",")
        self.origins = os.environ.get(
            "MARYADA_ALLOWED_ORIGINS", "http://127.0.0.1:*,http://localhost:*"
        ).split(",")
        if (
            not 1 <= self.port <= 65535
            or not all(self.hosts)
            or "*" in self.hosts
            or "*" in self.origins
        ):
            raise ValueError("invalid server address")
        self.model_backend = os.environ.get("MARYADA_MODEL_BACKEND", "unconfigured")
        if self.model_backend not in {"unconfigured", "anthropic", "bedrock"}:
            raise ValueError("invalid model backend")
        self.ttl = int(os.environ.get("MARYADA_RETENTION_SECONDS", "86400"))
        self.status_ttl = int(os.environ.get("MARYADA_STATUS_SECONDS", "300"))
        self.max_fetches = int(os.environ.get("MARYADA_MAX_PERIODIC_FETCHES", "12"))
        if not (
            60 <= self.ttl <= 31_536_000
            and 30 <= self.status_ttl <= 900
            and 1 <= self.max_fetches <= 100
        ):
            raise ValueError("invalid consent limits")
        key_file = os.environ.get("MARYADA_TRUSTED_KEYS", "")
        keys: dict[str, SigningKey] = {}
        if key_file:
            entries = json.loads(Path(key_file).read_text())
            if not isinstance(entries, list) or len(entries) > 100:
                raise ValueError("invalid trust file")
            for entry in entries:
                spec = KeySpec.model_validate(entry)
                if spec.kid in keys:
                    raise ValueError("duplicate trusted key identifier")
                keys[spec.kid] = SigningKey(
                    spec.institution, spec.role, Path(spec.pem_path).read_bytes()
                )
        self.verifier = JWSVerifier(keys)

    def issue(
        self,
        consent_id: str,
        fiu_id: str,
        minutes: int,
        *,
        tools: tuple[ToolName, ...],
        native_approval: bool = False,
    ) -> str:
        if not 1 <= minutes <= 60:
            raise ValueError("session lifetime must be between 1 and 60 minutes")
        binding = SessionBinding(
            session_id=secrets.token_urlsafe(24),
            consent_id=consent_id,
            fiu_id=fiu_id,
            expires_at=datetime.now(UTC) + timedelta(minutes=minutes),
            tools=tools,
            manifest_version=MANIFEST_VERSION,
            native_approval=native_approval,
        )
        return self.session_box.encrypt(binding.model_dump_json().encode()).decode()

    def verify_session(self, token: str) -> SessionBinding:
        try:
            if not 10 <= len(token) <= 2_048 or not token.isascii():
                raise ValueError("invalid bearer")
            session = SessionBinding.model_validate_json(
                self.session_box.decrypt(token.encode(), ttl=3600)
            )
            if session.expires_at <= datetime.now(UTC):
                raise ValueError("expired bearer")
        except (ValueError, ValidationError, InvalidToken) as exc:
            raise PolicyError(ErrorCode.UNAUTHENTICATED) from exc
        return session


def create_env(path: Path) -> None:
    values = {
        "MARYADA_OPERATOR_TOKEN": secrets.token_urlsafe(40),
        "MARYADA_INGRESS_TOKEN": secrets.token_urlsafe(40),
        "MARYADA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "MARYADA_RECEIPT_KEY": base64url(secrets.token_bytes(32)),
        "MARYADA_SESSION_KEY": base64url(secrets.token_bytes(32)),
        "MARYADA_MODEL_BACKEND": "unconfigured",
        "MARYADA_TRUSTED_KEYS": "",
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.writelines(f"{key}={value}\n" for key, value in values.items())

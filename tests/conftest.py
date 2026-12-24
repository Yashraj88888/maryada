import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from maryada_mcp.core.compiler import INDIA_TIME
from maryada_mcp.gateway.pipeline import Gateway
from maryada_mcp.gateway.settings import Settings, base64url


class Institution:
    def __init__(self, root: Path, env: pytest.MonkeyPatch) -> None:
        self.aa = Ed25519PrivateKey.generate()
        self.fiu = Ed25519PrivateKey.generate()
        for name, key in (("aa", self.aa), ("fiu", self.fiu)):
            from cryptography.hazmat.primitives import serialization

            (root / f"{name}.pem").write_bytes(
                key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
        trust = root / "trust.json"
        trust.write_text(
            json.dumps(
                [
                    {
                        "kid": name,
                        "institution": name,
                        "role": name,
                        "pem_path": str(root / f"{name}.pem"),
                    }
                    for name in ("aa", "fiu")
                ]
            )
        )
        import secrets

        env.setenv("MARYADA_TRUSTED_KEYS", str(trust))
        env.setenv("MARYADA_DB", str(root / "state.sqlite3"))
        env.setenv("MARYADA_OPERATOR_TOKEN", secrets.token_urlsafe(36))
        env.setenv("MARYADA_ENCRYPTION_KEY", Fernet.generate_key().decode())
        env.setenv("MARYADA_RECEIPT_KEY", base64url(secrets.token_bytes(32)))
        env.setenv("MARYADA_SESSION_KEY", base64url(secrets.token_bytes(32)))
        env.setenv("MARYADA_MODEL_BACKEND", "unconfigured")
        self.gateway = Gateway(Settings())
        self.now = datetime.now(UTC)
        self.start = self.now - timedelta(days=32)
        self.end = self.now - timedelta(days=2)
        self.fetched: dict[str, datetime] = {}

    def sign(self, value: dict[str, object], role: str) -> str:
        key = self.aa if role == "aa" else self.fiu
        protected = base64url(json.dumps({"alg": "EdDSA", "kid": role}).encode())
        data = base64url(json.dumps(value, separators=(",", ":")).encode())
        signing_input = f"{protected}.{data}".encode()
        return signing_input.decode() + "." + base64url(key.sign(signing_input))

    def consent(
        self,
        purpose: str = "103",
        consent_id: str = "consent-one",
        *,
        flow: str = "income-verification",
        **updates,
    ) -> str:
        wire = {
            "consentStart": (self.now - timedelta(days=1)).isoformat(),
            "consentExpiry": (self.now + timedelta(days=1)).isoformat(),
            "consentMode": "STORE",
            "fetchType": "ONETIME",
            "consentTypes": ["TRANSACTIONS"],
            "fiTypes": ["DEPOSIT"],
            "DataConsumer": {"id": "fiu", "type": "FIU"},
            "Accounts": [{"fipId": "bank", "linkRefNumber": "account", "fiType": "DEPOSIT"}],
            "Purpose": {"code": purpose, "text": "Income verification"},
            "FIDataRange": {"from": self.start.isoformat(), "to": self.end.isoformat()},
            "DataLife": {"unit": "DAY", "value": 1},
            "Frequency": {"unit": "DAY", "value": 1},
        }
        wire.update(updates)
        return self.sign(
            {
                "kind": "consent",
                "consent_id": consent_id,
                "flow": flow,
                "signed_consent": self.sign(wire, "aa"),
            },
            "fiu",
        )

    def status(self, state: str = "ACTIVE", sequence: int = 1, lifetime: int = 60) -> str:
        return self.sign(
            {
                "kind": "status",
                "consent_id": "consent-one",
                "fiu_id": "fiu",
                "status": state,
                "sequence": sequence,
                "occurred_at": self.now.isoformat(),
                "verified_until": (self.now + timedelta(seconds=lifetime)).isoformat(),
            },
            "aa",
        )

    def fetch(self, fetch_id: str = "first") -> str:
        return self.sign(
            {
                "kind": "fetch",
                "consent_id": "consent-one",
                "fetch_id": fetch_id,
                "window": {"start": self.start.isoformat(), "end": self.end.isoformat()},
            },
            "fiu",
        )

    def statement(
        self, *, fetch_id: str = "first", raw: bytes | None = None, bsa=None, documents=()
    ) -> str:
        if raw is None and bsa is None:
            raw = self.xml()
        return self.sign(
            {
                "kind": "statement",
                "currency": "INR",
                "consent_id": "consent-one",
                "fip_id": "bank",
                "link_ref": "account",
                "fetch_id": fetch_id,
                "fetched_at": self.fetched.setdefault(fetch_id, datetime.now(UTC)).isoformat(),
                "window": {"start": self.start.isoformat(), "end": self.end.isoformat()},
                "xml_base64": base64.b64encode(raw).decode() if raw else None,
                "bsa": bsa,
                "documents": list(documents),
            },
            "fiu",
        )

    def xml(self) -> bytes:
        import xml.etree.ElementTree as ET

        namespace = "http://api.rebit.org.in/FISchema/deposit"
        root = ET.Element(
            f"{{{namespace}}}Account",
            type="deposit",
            version="2.0.0",
            linkedAccRef="account",
            maskedAccNumber="XXXX0000",
        )
        container = ET.SubElement(
            root,
            f"{{{namespace}}}Transactions",
            startDate=self.start.astimezone(INDIA_TIME).date().isoformat(),
            endDate=self.end.astimezone(INDIA_TIME).date().isoformat(),
        )
        timestamp = (self.end - timedelta(days=1)).isoformat()
        for identifier, mode, amount, narration in (
            ("first", "NEFT", "12500.00", "NEFT SALARY"),
            ("second", "UPI", "30.00", "school fee"),
            ("third", "UPI", "20.00", "ordinary local shop"),
        ):
            ET.SubElement(
                container,
                f"{{{namespace}}}Transaction",
                type="CREDIT",
                mode=mode,
                amount=amount,
                transactionalBalance="20000",
                transactionTimestamp=timestamp,
                valueDate=timestamp,
                txnId=identifier,
                narration=narration,
            )
        return ET.tostring(root)


@pytest.fixture
def institution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Institution]:
    yield Institution(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def prevent_network_in_offline_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
):
    import socket

    if request.node.get_closest_marker("live_api") is None:

        def deny(*args, **kwargs):
            raise AssertionError("network access in offline test")

        monkeypatch.setattr(socket.socket, "connect", deny)
        monkeypatch.setattr(socket.socket, "connect_ex", deny)

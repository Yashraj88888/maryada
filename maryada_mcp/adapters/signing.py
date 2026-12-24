import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from maryada_mcp.core.policy_ir import ErrorCode, PolicyError

Role = Literal["aa", "fiu"]
BASE64URL = re.compile(rb"^[A-Za-z0-9_-]+$")


def decode_segment(segment: bytes) -> bytes:
    if not BASE64URL.fullmatch(segment):
        raise ValueError("invalid base64url")
    return base64.b64decode(segment + b"=" * (-len(segment) % 4), altchars=b"-_", validate=True)


def json_object(raw: bytes) -> dict[str, object]:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result

    value: object = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("object required")
    return value


@dataclass(frozen=True)
class SigningKey:
    institution: str
    role: Role
    pem: bytes


class JWSVerifier:
    def __init__(self, keys: dict[str, SigningKey]) -> None:
        self.keys: dict[str, tuple[SigningKey, rsa.RSAPublicKey | ed25519.Ed25519PublicKey]] = {}
        for kid, metadata in keys.items():
            key = serialization.load_pem_public_key(metadata.pem)
            if (
                isinstance(key, rsa.RSAPublicKey)
                and key.key_size >= 2048
                or isinstance(key, ed25519.Ed25519PublicKey)
            ):
                self.keys[kid] = (metadata, key)
            else:
                raise ValueError("unsupported verification key")

    def verify(self, token: bytes, role: Role) -> tuple[str, bytes]:
        try:
            protected, payload_segment, signature = token.strip().split(b".")
            if len(protected) > 2048 or len(signature) > 2048:
                raise ValueError("oversized header")
            header = json_object(decode_segment(protected))
            if not header.keys() <= {"alg", "kid", "typ", "b64", "crit"}:
                raise ValueError("unsupported protected header")
            kid = header.get("kid")
            if not isinstance(kid, str):
                raise ValueError("missing key id")
            metadata, key = self.keys[kid]
            if metadata.role != role:
                raise ValueError("key role mismatch")
            b64 = header.get("b64", True)
            if b64 is False and header.get("crit") == ["b64"]:
                payload = payload_segment
            elif b64 is True and "crit" not in header:
                payload = decode_segment(payload_segment)
            else:
                raise ValueError("unsupported payload encoding")
            signed = protected + b"." + payload_segment
            decoded_signature = decode_segment(signature)
            if isinstance(key, rsa.RSAPublicKey) and header.get("alg") == "RS256":
                key.verify(decoded_signature, signed, padding.PKCS1v15(), hashes.SHA256())
            elif isinstance(key, ed25519.Ed25519PublicKey) and header.get("alg") == "EdDSA":
                key.verify(decoded_signature, signed)
            else:
                raise ValueError("algorithm mismatch")
            json_object(payload)
        except (ValueError, InvalidSignature, KeyError, binascii.Error, RecursionError) as exc:
            raise PolicyError(ErrorCode.INVALID_SIGNATURE) from exc
        return metadata.institution, payload

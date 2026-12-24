import hashlib
import hmac
import json
from collections.abc import Iterable
from typing import Literal, Protocol

from pydantic import AwareDatetime

from .policy_ir import Contract, ErrorCode

GENESIS = "0" * 64


class ReceiptDraft(Contract):
    timestamp: AwareDatetime
    operation: Literal[
        "consent",
        "status",
        "statement",
        "approval",
        "income",
        "fetch",
        "quarantine",
        "suspension",
        "report",
    ]
    outcome: Literal["allow", "deny", "pending"]
    reason: ErrorCode | None = None
    duration_ms: int | None = None
    consent_ref: str | None = None
    consent_revision: int | None = None
    policy_version: Literal["1"] = "1"


class ProcessingReceipt(ReceiptDraft):
    sequence: int
    prev_hash: str
    entry_hash: str
    signature: str


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def seal_receipt(
    draft: ReceiptDraft, sequence: int, previous: str, key: bytes
) -> ProcessingReceipt:
    envelope = draft.model_dump(mode="json")
    payload = {"version": 1, "sequence": sequence, "previous": previous, "event": envelope}
    digest = hashlib.sha256(canonical(payload)).hexdigest()
    signature = hmac.digest(key, bytes.fromhex(digest), "sha256").hex()
    return ProcessingReceipt(
        **draft.model_dump(),
        sequence=sequence,
        prev_hash=previous,
        entry_hash=digest,
        signature=signature,
    )


def verify_chain(entries: Iterable[ProcessingReceipt], key: bytes, head: str) -> bool:
    previous = GENESIS
    for sequence, entry in enumerate(entries, 1):
        draft = ReceiptDraft.model_validate(
            entry.model_dump(include=set(ReceiptDraft.model_fields))
        )
        expected = seal_receipt(draft, sequence, previous, key)
        if entry != expected:
            return False
        previous = entry.entry_hash
    return hmac.compare_digest(previous, head)


class LedgerBackend(Protocol):
    def append(self, draft: ReceiptDraft) -> ProcessingReceipt: ...

    def checkpoint(self) -> tuple[int, str]: ...

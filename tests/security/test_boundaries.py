import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from maryada_mcp.adapters.model_client import QuarantineInput
from maryada_mcp.core.fast_path_parser import Category, DepositRow
from maryada_mcp.core.policy_ir import ErrorCode, PolicyError
from maryada_mcp.gateway.quarantine import Quarantine


@pytest.mark.asyncio
async def test_revocation_during_classification_discards_result(institution):
    gateway = institution.gateway
    started = asyncio.Event()
    release = asyncio.Event()

    class InFlight:
        async def extract(self, items: tuple[QuarantineInput, ...], schema: type[BaseModel]) -> str:
            started.set()
            await release.wait()
            return json.dumps(
                {"labels": [{"index": item.index, "category": "ORDINARY"} for item in items]}
            )

    gateway.quarantine = Quarantine(InFlight(), timeout=4)
    assert await gateway.consent(institution.consent().encode())
    assert await gateway.notification(institution.status().encode())
    assert await gateway.fetch(institution.fetch().encode())
    task = asyncio.create_task(gateway.statement(institution.statement().encode()))
    await asyncio.wait_for(started.wait(), 2)
    assert await gateway.notification(institution.status("REVOKED", 2).encode())
    release.set()
    with pytest.raises(PolicyError) as exc:
        await task
    assert exc.value.code == ErrorCode.CONSENT_REVOKED
    assert gateway.state.view(datetime.now(UTC))["available_statements"] == 0


@pytest.mark.asyncio
async def test_invalid_quarantine_index_has_no_amount():
    class Invalid:
        async def extract(self, items: tuple[QuarantineInput, ...], schema: type[BaseModel]) -> str:
            assert "<ID>" in items[0].remark
            return '{"labels":[{"index":99,"category":"ORDINARY"}]}'

    async def authorized() -> None:
        return None

    rows = (
        DepositRow(
            timestamp=datetime.now(UTC),
            paise=1000,
            credit=True,
            mode="UPI",
            narration="paid to merchant@upi",
        ),
    )
    (result,) = await Quarantine(Invalid()).apply(rows, authorized)
    assert result.category is Category.UNVERIFIED_EXTERNAL_TEXT
    assert result.paise == 0


def test_xml_fails_closed(institution):
    valid = institution.xml()
    bounds = institution.gateway.schema
    from maryada_mcp.core.policy_ir import DateWindow

    window = DateWindow(start=institution.start, end=institution.end)
    assert len(bounds.parse(valid, "account", window)) == 3
    with pytest.raises(PolicyError, match="INVALID_XML"):
        bounds.parse(b"<!DOCTYPE Account>" + valid, "account", window)
    with pytest.raises(PolicyError, match="INVALID_XML"):
        bounds.parse(valid.replace(b'amount="12500.00"', b'amount="NaN"'), "account", window)
    with pytest.raises(PolicyError, match="SCOPE_DENIED"):
        bounds.parse(valid, "another-account", window)
    clipped = DateWindow(start=institution.end - timedelta(seconds=1), end=institution.end)
    assert bounds.parse(valid, "account", clipped) == ()


@pytest.mark.asyncio
async def test_invalid_signature_and_stale_status(institution):
    gateway = institution.gateway
    body = bytearray(institution.consent().encode())
    body[len(body) - 12] = ord("A") if body[len(body) - 12] != 65 else ord("B")
    with pytest.raises(PolicyError, match="INVALID_SIGNATURE"):
        await gateway.consent(bytes(body))
    await gateway.consent(institution.consent().encode())
    with pytest.raises(PolicyError, match="STALE_STATUS"):
        await gateway.notification(institution.status(lifetime=1800).encode())


def test_receipt_anchor_detects_missing_tail_and_supports_prefix(institution):
    from maryada_mcp.core.receipt_ledger import ReceiptDraft

    state = institution.gateway.state
    first = state.record(
        ReceiptDraft(timestamp=datetime.now(UTC), operation="income", outcome="deny")
    )
    state.record(ReceiptDraft(timestamp=datetime.now(UTC), operation="income", outcome="pending"))
    valid, count, head = state.verify()
    assert valid and count == 2
    assert state.verify(first.entry_hash, 1)[0]
    assert not state.verify(first.entry_hash)[0]
    with state.transaction() as db:
        db.execute("DELETE FROM receipts WHERE sequence=2")
    assert state.verify()[0]
    assert not state.verify(head, 2)[0]


def test_scope_token_is_bound_and_cannot_be_changed(institution):
    settings = institution.gateway.settings
    secret = settings.issue("consent-one", "fiu", 10, tools=("get_income_summary",))
    assert settings.verify_session(secret).consent_id == "consent-one"
    tampered = ("a" if secret[0] != "a" else "b") + secret[1:]
    with pytest.raises(PolicyError, match="UNAUTHENTICATED"):
        settings.verify_session(tampered)


@pytest.mark.asyncio
async def test_provider_deadline_withholds_every_unverified_row():
    done = asyncio.Event()

    class SlowClassifer:
        async def extract(self, items: tuple[QuarantineInput, ...], schema: type[BaseModel]) -> str:
            await done.wait()
            return json.dumps({"labels": [{"index": 0, "category": "ORDINARY"}]})

    async def authorized() -> None:
        return None

    gate = Quarantine(SlowClassifer(), timeout=0.01)
    row = DepositRow(
        timestamp=datetime.now(UTC), paise=1000, credit=True, mode="UPI", narration="shop"
    )
    (result,) = await gate.apply((row,), authorized)
    assert result.category is Category.UNVERIFIED_EXTERNAL_TEXT and result.paise == 0
    done.set()
    await asyncio.gather(*gate.tasks)

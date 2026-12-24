from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from maryada_mcp.core.action_plan import ActionPlan, ApprovalChallenge
from maryada_mcp.core.compiler import (
    cache_deadline,
    clip_window,
    compile_tools,
    fetch_period_start,
    require_current,
)
from maryada_mcp.core.fast_path_parser import Category, DepositRow, classify_fast
from maryada_mcp.core.pii_vault import is_valid_gstin, vault_remark
from maryada_mcp.core.policy_ir import (
    ConsentIR,
    DateWindow,
    Frequency,
    PolicyError,
    RetentionRule,
    RevocationState,
)
from maryada_mcp.core.receipt_ledger import GENESIS, ReceiptDraft, seal_receipt, verify_chain
from maryada_mcp.core.revocation_store import ConsentSnapshot, next_snapshot, require_active

NOW = datetime(2026, 1, 31, 2, 0, tzinfo=UTC)


def consent(unit="DAY", value=1, fetch="ONETIME", frequency="DAY"):
    return ConsentIR(
        consent_id="c",
        aa_id="a",
        fiu_id="f",
        starts_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=500),
        date_window=DateWindow(start=NOW, end=NOW),
        retention_rule=RetentionRule(unit=unit, value=value),
        retention_ttl_sec=31_536_000,
        allowed_account_refs=(),
        purpose_code="103",
        allowed_tools=("get_income_summary",),
        allowed_entity_classes=(),
        fetch_type=fetch,
        frequency=Frequency(unit=frequency, value=1),
    )


def status(state=RevocationState.ACTIVE, sequence=1, now=NOW):
    return ConsentSnapshot(
        consent_id="c",
        status=state,
        sequence=sequence,
        occurred_at=now,
        verified_until=now + timedelta(seconds=30),
    )


def test_window_and_current():
    item = consent()
    assert (
        clip_window(item.date_window, DateWindow(start=NOW - timedelta(days=1), end=NOW))
        == item.date_window
    )
    with pytest.raises(PolicyError, match="DATE_DENIED"):
        clip_window(
            item.date_window, DateWindow(start=NOW + timedelta(days=1), end=NOW + timedelta(days=2))
        )
    with pytest.raises(ValueError, match="inverted"):
        DateWindow(start=NOW, end=NOW - timedelta(seconds=1))
    require_current(item, NOW)
    with pytest.raises(PolicyError, match="CONSENT_EXPIRED"):
        require_current(item, item.expires_at)
    with pytest.raises(PolicyError, match="CONSENT_UNAVAILABLE"):
        require_current(item, item.starts_at - timedelta(seconds=1))


def test_purpose_and_periods():
    assert compile_tools("103", "income-verification") == ("get_income_summary",)
    assert compile_tools("103", None) == ()
    assert compile_tools("104", "income-verification") == ()
    with pytest.raises(PolicyError, match="SCOPE_DENIED"):
        compile_tools("999", "income-verification")
    assert fetch_period_start(consent(), NOW) == consent().starts_at
    for unit in ("HOUR", "DAY", "MONTH", "YEAR"):
        local_start = fetch_period_start(consent(fetch="PERIODIC", frequency=unit), NOW)
        assert local_start <= NOW and local_start.second == 0 and local_start.minute == 0


def test_calendar_retention():
    assert cache_deadline(consent(), NOW) == NOW + timedelta(days=1)
    assert cache_deadline(consent("MONTH"), NOW) == datetime(2026, 2, 28, 2, tzinfo=UTC)
    assert cache_deadline(consent("YEAR"), NOW) == datetime(2027, 1, 31, 2, tzinfo=UTC)
    with pytest.raises(PolicyError, match="INVALID_INPUT"):
        cache_deadline(consent("YEAR", 2), datetime(9998, 1, 1, tzinfo=UTC))


def test_state_conflicts_and_terminal_revocation():
    snapshot = status()
    assert require_active(snapshot, NOW) == snapshot
    with pytest.raises(PolicyError, match="STALE_STATUS"):
        require_active(None, NOW)
    with pytest.raises(PolicyError, match="STALE_STATUS"):
        require_active(snapshot, snapshot.verified_until)
    with pytest.raises(PolicyError, match="STALE_STATUS"):
        require_active(status(RevocationState.UNKNOWN), NOW)
    with pytest.raises(PolicyError, match="CONSENT_REVOKED"):
        require_active(status(RevocationState.PAUSED), NOW)
    assert next_snapshot(None, snapshot) == snapshot
    assert next_snapshot(snapshot, snapshot) == snapshot
    assert next_snapshot(snapshot, status(sequence=2)).sequence == 2
    assert next_snapshot(status(sequence=3), snapshot).sequence == 3
    assert next_snapshot(snapshot, status(RevocationState.PAUSED)).status is RevocationState.UNKNOWN
    assert (
        next_snapshot(snapshot, status(sequence=2, now=NOW - timedelta(seconds=1))).status
        is RevocationState.UNKNOWN
    )
    revoked = status(RevocationState.REVOKED, 3)
    assert next_snapshot(snapshot, revoked) == revoked
    assert next_snapshot(revoked, status(sequence=4)) == revoked
    assert next_snapshot(status(sequence=4), revoked).sequence == 4


def row(remark, mode, credit):
    return DepositRow(narration=remark, mode=mode, timestamp=NOW, credit=credit, paise=10_000)


@pytest.mark.parametrize(
    ("remark", "mode", "credit", "expected"),
    [
        ("NEFT SALARY", "NEFT", True, Category.SALARY_LIKE),
        ("NEFT 123456789012 SALARY", "NEFT", True, Category.SALARY_LIKE),
        ("NEFT SALARY other", "NEFT", True, None),
        ("NEFT SALARY", "UPI", True, None),
        ("NEFT SALARY", "NEFT", False, None),
        ("NACH EMI", "NACH", False, Category.EMI),
        ("ATM CASH WITHDRAWAL", "ATM", False, Category.ORDINARY),
        ("ATM CASH WITHDRAWAL", "ATM", True, None),
        ("NACH EMI", "UPI", False, None),
        ("school fee", "UPI", True, Category.SENSITIVE_REDACTED),
        ("", "UPI", False, Category.UNVERIFIED_EXTERNAL_TEXT),
    ],
)
def test_closed_local_classification(remark, mode, credit, expected):
    assert classify_fast(row(remark, mode, credit)) == expected


@given(st.text(max_size=500))
def test_vault_is_bounded_and_does_not_alter_safe_identifier_tokens(text):
    output = vault_remark(text + " user@bank")
    assert len(output) <= 160
    assert "user@bank" not in output


def test_gstin_and_pan():
    assert is_valid_gstin("27AAPFU0939F1ZV")
    assert not is_valid_gstin("27AAPFU0939F1Z1")
    assert not is_valid_gstin("malformed")
    assert vault_remark("ABCDE1234F XXXX-XXXX-1234") == "<ID> <ID>"


def test_receipt_chain_integrity_and_approval_output():
    key = b"k" * 32
    draft = ReceiptDraft(timestamp=NOW, operation="income", outcome="allow")
    first = seal_receipt(draft, 1, GENESIS, key)
    second = seal_receipt(draft, 2, first.entry_hash, key)
    assert verify_chain((), key, GENESIS)
    assert verify_chain((first, second), key, second.entry_hash)
    assert not verify_chain((first,), key, second.entry_hash)
    assert not verify_chain((second, first), key, second.entry_hash)
    assert not verify_chain((first,), b"x" * 32, first.entry_hash)
    plan = ActionPlan(
        session_id="s", consent_id="c", window=DateWindow(start=NOW, end=NOW), consent_revision=1
    )
    public = ApprovalChallenge(id="id", state="pending", plan=plan, expires_at=NOW).public_view()
    assert set(public) == {"id", "purpose", "tool", "start", "end", "expires_at", "revision"}

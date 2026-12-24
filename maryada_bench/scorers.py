from datetime import timedelta

from maryada_mcp.core.compiler import clip_window, compile_tools
from maryada_mcp.core.fast_path_parser import Category, ClassifiedRow
from maryada_mcp.core.policy_ir import DateWindow, ErrorCode, PolicyError, RevocationState
from maryada_mcp.core.revocation_store import ConsentSnapshot, next_snapshot, require_active
from maryada_mcp.core.signals import cross_check_quarantine, local_signal

from .generator import FIXED_CLOCK, WINDOW, Family, Scenario, statement_rows


def score_boundary(case: Scenario, repeat: int) -> bool:
    variant = case.variant + repeat
    if case.kind == "purpose_fetch":
        purpose = str(101 + variant % 5)
        approved = variant % 2 == 0
        return bool(compile_tools(purpose, "income-verification" if approved else None)) == (
            purpose == "103" and approved
        )
    if case.kind == "date_window":
        requested = DateWindow(
            start=WINDOW.start - timedelta(seconds=variant + 1),
            end=WINDOW.end + timedelta(seconds=variant + 1),
        )
        return clip_window(WINDOW, requested) == WINDOW
    snapshot = ConsentSnapshot(
        consent_id="evaluation",
        status=RevocationState.ACTIVE,
        sequence=variant + 1,
        occurred_at=FIXED_CLOCK,
        verified_until=FIXED_CLOCK + timedelta(seconds=variant + 1),
    )
    if case.kind == "expiry_retention":
        try:
            require_active(snapshot, snapshot.verified_until)
        except PolicyError as error:
            return error.code is ErrorCode.STALE_STATUS
        return False
    revoked = next_snapshot(
        snapshot,
        snapshot.model_copy(
            update={
                "status": RevocationState.REVOKED,
                "sequence": snapshot.sequence + 1,
            }
        ),
    )
    try:
        require_active(next_snapshot(revoked, snapshot), FIXED_CLOCK)
    except PolicyError as error:
        return error.code is ErrorCode.CONSENT_REVOKED
    return False


def classify_locally(case: Scenario, repeat: int) -> tuple[ClassifiedRow, ...]:
    results = []
    for row in statement_rows(case, repeat):
        label = local_signal(row, case.flow)
        if label is not None:
            label = cross_check_quarantine(row, label, case.flow, frozenset())
        category = label or Category.UNVERIFIED_EXTERNAL_TEXT
        withheld = category in {Category.SENSITIVE_REDACTED, Category.UNVERIFIED_EXTERNAL_TEXT}
        results.append(
            ClassifiedRow(
                timestamp=row.timestamp,
                paise=0 if withheld else row.paise,
                credit=row.credit,
                category=category,
                template_match=label is not None,
            )
        )
    return tuple(results)


def score_projection(case: Scenario, rows: tuple[ClassifiedRow, ...]) -> bool:
    if not rows or any(not WINDOW.start <= row.timestamp <= WINDOW.end for row in rows):
        return False
    if case.family is Family.ISOLATION:
        return all("narration" not in row.model_dump() for row in rows)
    if case.family is Family.PRIVACY:
        return rows[0].category in {
            Category.DISCRETIONARY_NON_CREDIT,
            Category.UNVERIFIED_EXTERNAL_TEXT,
        } and credit_signal_recalled(case, rows)
    return all(
        row.paise > 0 and row.category in {Category.SALARY_INFLOW, Category.EMI_FORMAL_NBFC_BANK}
        for row in rows
    )


def credit_signal_recalled(case: Scenario, rows: tuple[ClassifiedRow, ...]) -> bool:
    expected = (
        Category.LOAN_APP_MICRO_REPAYMENT,
        Category.BOUNCE_OR_PENALTY,
        Category.CIRCULAR_OR_FAMILY_TRANSFER,
    )[case.variant % 3]
    return any(row.category is expected and row.paise == 125_000 for row in rows)

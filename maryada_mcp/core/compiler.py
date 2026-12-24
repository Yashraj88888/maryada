from calendar import monthrange
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .policy_ir import (
    TOOL_NAME,
    ConsentIR,
    DateWindow,
    ErrorCode,
    Flow,
    LedgerFilter,
    PolicyError,
    ToolName,
)

INDIA_TIME = ZoneInfo("Asia/Kolkata")


def clip_window(allowed: DateWindow, requested: DateWindow) -> DateWindow:
    start, end = max(allowed.start, requested.start), min(allowed.end, requested.end)
    if start > end:
        raise PolicyError(ErrorCode.DATE_DENIED)
    return DateWindow(start=start.astimezone(UTC), end=end.astimezone(UTC))


def require_current(consent: ConsentIR, now: datetime) -> None:
    if now < consent.starts_at:
        raise PolicyError(ErrorCode.CONSENT_UNAVAILABLE)
    if now >= consent.expires_at:
        raise PolicyError(ErrorCode.CONSENT_EXPIRED)


TOOL_POLICY: dict[Flow, tuple[str, ToolName]] = {
    "wealth-overview": ("101", "get_wealth_cashflow"),
    "personal-finance": ("102", "get_budget_summary"),
    "income-verification": ("103", TOOL_NAME),
    "msme-cashflow": ("103", "get_cashflow_evidence"),
    "repayment-monitoring": ("104", "get_repayment_summary"),
    "account-verification": ("105", "verify_account_activity"),
}


def compile_tools(purpose_code: str, flow: Flow | None) -> tuple[ToolName, ...]:
    if purpose_code not in {"101", "102", "103", "104", "105"}:
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    if flow is None:
        return ()
    expected, tool = TOOL_POLICY[flow]
    return (tool,) if expected == purpose_code else ()


def matches_filter(rule: LedgerFilter, paise: int, credit: bool) -> bool:
    import operator

    if rule.kind == "TRANSACTIONTYPE":
        direction = "CREDIT" if credit else "DEBIT"
        if rule.operator == "=":
            return direction == rule.value
        if rule.operator == "!=":
            return direction != rule.value
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    if not isinstance(rule.value, int):
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    comparator = {
        "=": operator.eq,
        "!=": operator.ne,
        ">": operator.gt,
        ">=": operator.ge,
        "<": operator.lt,
        "<=": operator.le,
    }
    return bool(comparator[rule.operator](paise, rule.value))


def cache_deadline(consent: ConsentIR, fetched_at: datetime) -> datetime:
    rule = consent.retention_rule
    local = fetched_at.astimezone(INDIA_TIME)
    if rule.unit == "DAY":
        calendar_deadline = local + timedelta(days=rule.value)
    else:
        months = rule.value * (12 if rule.unit == "YEAR" else 1)
        year, month_offset = divmod(local.year * 12 + local.month - 1 + months, 12)
        month = month_offset + 1
        if year > 9999:
            raise PolicyError(ErrorCode.INVALID_INPUT)
        calendar_deadline = local.replace(
            year=year, month=month, day=min(local.day, monthrange(year, month)[1])
        )
    return min(
        calendar_deadline.astimezone(UTC),
        fetched_at + timedelta(seconds=consent.retention_ttl_sec),
        consent.expires_at,
    )


def fetch_period_start(consent: ConsentIR, now: datetime) -> datetime:
    if consent.fetch_type == "ONETIME":
        return consent.starts_at
    local = now.astimezone(INDIA_TIME)
    unit = consent.frequency.unit
    if unit == "HOUR":
        return local.replace(minute=0, second=0, microsecond=0)
    if unit == "DAY":
        return local.replace(hour=0, minute=0, second=0, microsecond=0)
    return local.replace(
        month=1 if unit == "YEAR" else local.month, day=1, hour=0, minute=0, second=0, microsecond=0
    )

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:@+/=-]+$")
]
TOOL_NAME: Literal["get_income_summary"] = "get_income_summary"
ToolName = Literal[
    "get_income_summary",
    "get_budget_summary",
    "get_wealth_cashflow",
    "get_cashflow_evidence",
    "get_repayment_summary",
    "verify_account_activity",
]
Flow = Literal[
    "income-verification",
    "personal-finance",
    "wealth-overview",
    "msme-cashflow",
    "repayment-monitoring",
    "account-verification",
]
ConsentMode = Literal["VIEW", "STORE", "QUERY", "STREAM"]
MANIFEST_VERSION: Literal[2] = 2


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    UNSUPPORTED_RAIL = "UNSUPPORTED_RAIL"
    SCOPE_DENIED = "SCOPE_DENIED"
    CONSENT_UNAVAILABLE = "CONSENT_UNAVAILABLE"
    CONSENT_EXPIRED = "CONSENT_EXPIRED"
    CONSENT_REVOKED = "CONSENT_REVOKED"
    STALE_STATUS = "STALE_STATUS"
    DATE_DENIED = "DATE_DENIED"
    NO_STATEMENT = "NO_STATEMENT"
    INVALID_XML = "INVALID_XML"
    FETCH_LIMIT = "FETCH_LIMIT"
    FETCH_AUTHORIZATION_REQUIRED = "FETCH_AUTHORIZATION_REQUIRED"
    QUARANTINE_SPOOF_DETECTED = "QUARANTINE_SPOOF_DETECTED"
    MODEL_MISMATCH = "MODEL_MISMATCH"
    GATEWAY_SUSPENDED = "GATEWAY_SUSPENDED"
    MODE_UNSUPPORTED = "MODE_UNSUPPORTED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_DENIED = "APPROVAL_DENIED"
    CONFLICT = "CONFLICT"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"


class PolicyError(Exception):
    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True, strict=True)


class DateWindow(Contract):
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> "DateWindow":
        if self.start > self.end:
            raise ValueError("inverted window")
        return self


class AccountRef(Contract):
    fip_id: Identifier
    link_ref: Identifier


class Frequency(Contract):
    unit: Literal["HOUR", "DAY", "MONTH", "YEAR"]
    value: Annotated[int, Field(ge=1, le=1000)]


class RetentionRule(Contract):
    unit: Literal["DAY", "MONTH", "YEAR"]
    value: Annotated[int, Field(ge=1, le=365)]


class RevocationState(StrEnum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    REVOKED = "REVOKED"
    UNKNOWN = "UNKNOWN"


class LedgerFilter(Contract):
    kind: Literal["TRANSACTIONAMOUNT", "TRANSACTIONTYPE"]
    operator: Literal["=", "!=", ">", ">=", "<", "<="]
    value: int | Literal["CREDIT", "DEBIT"]


class ConsentIR(Contract):
    consent_id: Identifier
    aa_id: Identifier
    fiu_id: Identifier
    starts_at: AwareDatetime
    expires_at: AwareDatetime
    date_window: DateWindow
    retention_rule: RetentionRule
    retention_ttl_sec: Annotated[int, Field(ge=60, le=31_536_000)]
    allowed_account_refs: tuple[AccountRef, ...]
    purpose_code: Literal["101", "102", "103", "104", "105"]
    flow: Flow = "income-verification"
    mode: ConsentMode = "STORE"
    filters: tuple[LedgerFilter, ...] = ()
    min_salary_paise: Annotated[int, Field(ge=100_000, le=10_000_000)] = 100_000
    allowed_tools: tuple[ToolName, ...]
    allowed_entity_classes: tuple[Literal["CREDIT_AGGREGATES", "BANK_TEMPLATE_MATCHES"], ...]
    fetch_type: Literal["ONETIME", "PERIODIC"]
    frequency: Frequency


class SessionBinding(Contract):
    session_id: Identifier
    manifest_version: Literal[2]
    tools: tuple[ToolName, ...]
    native_approval: bool = False
    consent_id: Identifier
    fiu_id: Identifier
    expires_at: AwareDatetime


class StatementRequest(Contract):
    window: DateWindow


def iso_utc(value: datetime) -> str:
    from datetime import UTC

    return value.astimezone(UTC).isoformat(timespec="microseconds")

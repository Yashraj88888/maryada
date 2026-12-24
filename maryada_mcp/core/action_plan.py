from typing import Literal

from pydantic import AwareDatetime

from maryada_mcp.core.policy_ir import Contract, DateWindow, Flow, Identifier, ToolName


class ActionPlan(Contract):
    session_id: Identifier
    consent_id: Identifier
    purpose: Flow = "income-verification"
    tool: ToolName = "get_income_summary"
    window: DateWindow
    consent_revision: int
    dataset_digest: str = ""


class ApprovalChallenge(Contract):
    id: Identifier
    state: Literal["pending", "approved", "denied", "consumed"]
    plan: ActionPlan
    expires_at: AwareDatetime

    def public_view(self) -> dict[str, str | int]:
        return {
            "id": self.id,
            "purpose": self.plan.purpose,
            "tool": self.plan.tool,
            "start": self.plan.window.start.isoformat(),
            "end": self.plan.window.end.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "revision": self.plan.consent_revision,
        }


class IncomeMonth(Contract):
    month: str
    observed_credits_paise: int
    credit_count: int
    salary_template_credit_count: int


class IncomeSummary(Contract):
    status: Literal["complete"] = "complete"
    window: DateWindow
    months: tuple[IncomeMonth, ...]
    omitted_rows: int
    receipt_sequence: int


class ApprovalRequired(Contract):
    status: Literal["approval_required"] = "approval_required"


class EvidenceBucket(Contract):
    month: str
    category: str
    count: int
    credit_paise: int
    debit_paise: int


class EvidenceSummary(Contract):
    status: Literal["complete"] = "complete"
    purpose: Flow
    window: DateWindow
    buckets: tuple[EvidenceBucket, ...] = ()
    observed_activity: bool = False
    verified_accounts: int | None = None
    recurring_rounded_credits: int | None = None
    business_hours_credits: int | None = None
    omitted_rows: int = 0
    receipt_sequence: int

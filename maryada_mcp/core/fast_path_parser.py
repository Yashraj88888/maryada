import re
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime

from .pii_vault import vault_remark
from .policy_ir import Contract


class Category(StrEnum):
    ORDINARY = "ORDINARY"
    SALARY_LIKE = "SALARY_LIKE"
    EMI = "EMI"
    SENSITIVE_REDACTED = "SENSITIVE_REDACTED"
    SALARY_INFLOW = "SALARY_INFLOW"
    BUSINESS_RECEIPT = "BUSINESS_RECEIPT"
    EMI_FORMAL_NBFC_BANK = "EMI_FORMAL_NBFC_BANK"
    LOAN_APP_MICRO_REPAYMENT = "LOAN_APP_MICRO_REPAYMENT"
    BOUNCE_OR_PENALTY = "BOUNCE_OR_PENALTY"
    SPECULATIVE_GAMING_FNO = "SPECULATIVE_GAMING_FNO"
    CIRCULAR_OR_FAMILY_TRANSFER = "CIRCULAR_OR_FAMILY_TRANSFER"
    CASH_ATM_WITHDRAWAL = "CASH_ATM_WITHDRAWAL"
    RENT_OR_UTILITY = "RENT_OR_UTILITY"
    DISCRETIONARY_NON_CREDIT = "DISCRETIONARY_NON_CREDIT"
    INCOME = "INCOME"
    HOUSING_AND_UTILITIES = "HOUSING_AND_UTILITIES"
    EMI_AND_DEBT = "EMI_AND_DEBT"
    FOOD_AND_GROCERIES = "FOOD_AND_GROCERIES"
    TRANSPORT_AND_TRAVEL = "TRANSPORT_AND_TRAVEL"
    HEALTH_GENERAL = "HEALTH_GENERAL"
    EDUCATION_GENERAL = "EDUCATION_GENERAL"
    DONATION_GENERAL = "DONATION_GENERAL"
    INVESTMENT_AND_SAVINGS = "INVESTMENT_AND_SAVINGS"
    DISCRETIONARY_OTHER = "DISCRETIONARY_OTHER"
    UNVERIFIED_EXTERNAL_TEXT = "UNVERIFIED_EXTERNAL_TEXT"


BankSignal = Literal[
    "PAYROLL", "BUSINESS", "FORMAL_EMI", "LOAN_APP", "RETURN", "TRADING", "OWN_TRANSFER"
]
RailKind = Literal["UNKNOWN", "P2P", "P2M", "CORPORATE"]
DocumentSource = Literal["payment_sms", "gst_invoice_text"]


class DepositRow(Contract):
    timestamp: AwareDatetime
    paise: int
    credit: bool
    mode: str
    narration: str
    bank_id: str = ""
    transaction_id: str = ""
    counterparty_ref: str | None = None
    bank_signal: BankSignal | None = None
    rail_kind: RailKind = "UNKNOWN"
    document_text: str = ""
    document_source: DocumentSource | None = None


class ClassifiedRow(Contract):
    timestamp: AwareDatetime
    paise: int
    credit: bool
    category: Category
    template_match: bool
    recurring_rounded_credit: bool = False
    business_hours_credit: bool = False


SENSITIVE = re.compile(
    r"(?<!\w)(?:oncology|chemotherapy|hospital|clinic|pharmacy|mandir|masjid|church|temple|"
    r"gurudwara|school|tuition|childcare|instant[ -]loan|कैंसर|अस्पताल|मंदिर|स्कूल)(?!\w)",
    re.I,
)
SALARY = re.compile(
    r"(?:NEFT|IMPS|ACH|NACH)[ /:-]+(?:(?:CR|CREDIT)[ /:-]+)?(?:<ID>[ /:-]+)?(?:SALARY|PAYROLL)",
    re.I,
)
STANDARD_DEBIT = re.compile(
    r"(?:ATM[ /:-]+(?:CASH[ /:-]+)?WITHDRAWAL|(?:ACH|NACH)[ /:-]+EMI)", re.I
)


CBS_DELIMITERS = {
    "HDFC": r"[/\-]+",
    "SBI": r"[/\-]+",
    "ICICI": r"[-]+",
    "AXIS": r"\s+",
    "KOTAK": r"[/]+",
}
FIP_PREFIX = re.compile(r"^(HDFC|SBI|ICICI|AXIS|KOTAK)(?:BANK)?(?:[._:@-]|$)", re.I)


def normalize_cbs(narration: str, bank_id: str) -> str:
    remark = vault_remark(narration).strip()
    bank = FIP_PREFIX.match(bank_id)
    if bank is None:
        return remark
    return re.sub(CBS_DELIMITERS[bank[1].upper()], " ", remark).strip()


def classify_fast(row: DepositRow) -> Category | None:
    remark = normalize_cbs(row.narration, row.bank_id)
    if SENSITIVE.search(remark):
        return Category.SENSITIVE_REDACTED
    if row.credit and row.mode in {"NEFT", "IMPS", "NACH", "ECS"} and SALARY.fullmatch(remark):
        return Category.SALARY_LIKE
    if not row.credit and row.mode in {"ATM", "NACH", "ECS"} and STANDARD_DEBIT.fullmatch(remark):
        return Category.EMI if remark.upper().endswith("EMI") else Category.ORDINARY
    if not remark:
        return Category.UNVERIFIED_EXTERNAL_TEXT
    return None

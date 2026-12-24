import re
from collections import defaultdict

from .compiler import INDIA_TIME
from .fast_path_parser import SENSITIVE, Category, DepositRow, classify_fast
from .pii_vault import vault_remark
from .policy_ir import Flow

WITHHELD = Category.UNVERIFIED_EXTERNAL_TEXT
CASH_FLOW = {
    Category.SALARY_INFLOW,
    Category.BUSINESS_RECEIPT,
    Category.EMI_FORMAL_NBFC_BANK,
    Category.LOAN_APP_MICRO_REPAYMENT,
    Category.BOUNCE_OR_PENALTY,
    Category.SPECULATIVE_GAMING_FNO,
    Category.CIRCULAR_OR_FAMILY_TRANSFER,
    Category.CASH_ATM_WITHDRAWAL,
    Category.RENT_OR_UTILITY,
    Category.DISCRETIONARY_NON_CREDIT,
    WITHHELD,
}
PFM = {
    Category.INCOME,
    Category.HOUSING_AND_UTILITIES,
    Category.EMI_AND_DEBT,
    Category.FOOD_AND_GROCERIES,
    Category.TRANSPORT_AND_TRAVEL,
    Category.HEALTH_GENERAL,
    Category.EDUCATION_GENERAL,
    Category.DONATION_GENERAL,
    Category.INVESTMENT_AND_SAVINGS,
    Category.DISCRETIONARY_OTHER,
    WITHHELD,
}
LEGACY = {
    Category.ORDINARY,
    Category.SALARY_LIKE,
    Category.EMI,
    Category.SENSITIVE_REDACTED,
    WITHHELD,
}
REPAYMENT = {
    Category.EMI_FORMAL_NBFC_BANK,
    Category.LOAN_APP_MICRO_REPAYMENT,
    Category.BOUNCE_OR_PENALTY,
    WITHHELD,
}
WEALTH = {Category.INCOME, Category.INVESTMENT_AND_SAVINGS, Category.DISCRETIONARY_OTHER, WITHHELD}

CONTEXT = re.compile(
    r"(?<!\w)(?:caste|politic(?:al|s)?|election|legal[ -]aid|bail|litigation|जाति|चुनाव)(?!\w)", re.I
)
PFM_SENSITIVE_BUCKETS = (
    (
        Category.HEALTH_GENERAL,
        re.compile(r"\b(?:oncology|chemotherapy|hospital|clinic|pharmacy|कैंसर|अस्पताल)\b", re.I),
    ),
    (Category.EDUCATION_GENERAL, re.compile(r"\b(?:school|tuition|childcare|स्कूल)\b", re.I)),
    (Category.DONATION_GENERAL, re.compile(r"\b(?:donation|दान)\b", re.I)),
)
RETURN = re.compile(
    r"(?:NACH|ECS|CHQ)[ /:-]+(?:<ID>[ /:-]+)?(?:RTN|RETURN|BOUNCE)(?:[ /:-]+(?:FEE|CHARGE))?", re.I
)
MONTHLY_MINIMUM_PAISE = 100_000


def allowed_categories(flow: Flow) -> frozenset[Category]:
    return frozenset(
        {
            "personal-finance": PFM,
            "wealth-overview": WEALTH,
            "msme-cashflow": CASH_FLOW,
            "repayment-monitoring": REPAYMENT,
            "income-verification": LEGACY,
            "account-verification": {WITHHELD},
        }[flow]
    )


def recurring_counterparties(
    rows: tuple[DepositRow, ...], minimum_paise: int = MONTHLY_MINIMUM_PAISE
) -> frozenset[str]:
    months: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if row.credit and row.counterparty_ref and row.paise >= minimum_paise:
            months[row.counterparty_ref].add(row.timestamp.astimezone(INDIA_TIME).strftime("%Y-%m"))
    return frozenset(key for key, values in months.items() if len(values) >= 3)


def cross_check_quarantine(
    row: DepositRow,
    label: Category,
    flow: Flow,
    recurring: frozenset[str],
    minimum_paise: int = MONTHLY_MINIMUM_PAISE,
) -> Category:
    if label not in allowed_categories(flow):
        return WITHHELD
    if label in {Category.SALARY_INFLOW, Category.SALARY_LIKE}:
        if not (
            row.credit
            and row.paise >= minimum_paise
            and (
                (row.bank_signal == "PAYROLL" and row.rail_kind == "CORPORATE")
                or (
                    row.mode in {"NEFT", "IMPS", "NACH", "ECS"}
                    and row.rail_kind != "P2P"
                    and classify_fast(row) is Category.SALARY_LIKE
                )
                or (
                    row.counterparty_ref is not None
                    and row.counterparty_ref in recurring
                    and row.bank_signal == "PAYROLL"
                )
            )
        ):
            return WITHHELD
    elif label is Category.BUSINESS_RECEIPT:
        if not row.credit or row.bank_signal != "BUSINESS":
            return WITHHELD
    elif label is Category.BOUNCE_OR_PENALTY:
        if row.credit or not (
            row.bank_signal == "RETURN" or RETURN.fullmatch(vault_remark(row.narration).strip())
        ):
            return WITHHELD
    elif label is Category.LOAN_APP_MICRO_REPAYMENT:
        if row.credit or row.bank_signal != "LOAN_APP":
            return WITHHELD
    elif label is Category.EMI_FORMAL_NBFC_BANK:
        if row.credit or not (
            row.bank_signal == "FORMAL_EMI" or classify_fast(row) is Category.EMI
        ):
            return WITHHELD
    elif label is Category.SPECULATIVE_GAMING_FNO:
        if row.credit or row.bank_signal != "TRADING":
            return WITHHELD
    elif label is Category.CIRCULAR_OR_FAMILY_TRANSFER:
        if row.bank_signal != "OWN_TRANSFER":
            return WITHHELD
    elif label is Category.CASH_ATM_WITHDRAWAL and (row.credit or row.mode != "ATM"):
        return WITHHELD
    elif label is Category.INCOME and not row.credit:
        return WITHHELD
    elif (
        flow in {"personal-finance", "msme-cashflow"}
        and row.credit
        and label
        not in {
            Category.INCOME,
            Category.DISCRETIONARY_OTHER,
            Category.DISCRETIONARY_NON_CREDIT,
            WITHHELD,
        }
        and label
        not in {
            Category.SALARY_INFLOW,
            Category.BUSINESS_RECEIPT,
            Category.CIRCULAR_OR_FAMILY_TRANSFER,
        }
    ):
        return WITHHELD
    return label


def local_signal(row: DepositRow, flow: Flow) -> Category | None:
    if flow == "account-verification":
        return WITHHELD
    if flow == "income-verification":
        return classify_fast(row)
    trusted_labels = {
        "PAYROLL": Category.SALARY_INFLOW,
        "BUSINESS": Category.BUSINESS_RECEIPT,
        "FORMAL_EMI": Category.EMI_FORMAL_NBFC_BANK,
        "LOAN_APP": Category.LOAN_APP_MICRO_REPAYMENT,
        "RETURN": Category.BOUNCE_OR_PENALTY,
        "TRADING": Category.SPECULATIVE_GAMING_FNO,
        "OWN_TRANSFER": Category.CIRCULAR_OR_FAMILY_TRANSFER,
    }
    if flow in {"msme-cashflow", "repayment-monitoring"} and row.bank_signal:
        return trusted_labels[row.bank_signal]
    remark = vault_remark((row.narration + " " + row.document_text).strip())
    if flow == "personal-finance" and not row.credit and not CONTEXT.search(remark):
        for bucket, pattern in PFM_SENSITIVE_BUCKETS:
            if pattern.search(remark):
                return bucket
    if SENSITIVE.search(remark) or CONTEXT.search(remark):
        if flow == "msme-cashflow" and not row.credit:
            return Category.DISCRETIONARY_NON_CREDIT
        if flow in {"wealth-overview", "personal-finance"} and not row.credit:
            return Category.DISCRETIONARY_OTHER
        return WITHHELD
    if flow == "repayment-monitoring" and not row.credit and RETURN.fullmatch(remark):
        return Category.BOUNCE_OR_PENALTY
    standard = classify_fast(row)
    if standard is Category.SALARY_LIKE:
        return (
            Category.INCOME
            if flow in {"personal-finance", "wealth-overview"}
            else Category.SALARY_INFLOW
        )
    if standard is Category.EMI:
        return (
            Category.EMI_AND_DEBT if flow == "personal-finance" else Category.EMI_FORMAL_NBFC_BANK
        )
    if standard is Category.ORDINARY and flow == "msme-cashflow":
        return Category.CASH_ATM_WITHDRAWAL
    if standard is WITHHELD and not row.document_text:
        return WITHHELD
    return None

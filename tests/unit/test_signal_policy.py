from datetime import UTC, datetime

import pytest

from maryada_mcp.core.compiler import compile_tools, matches_filter
from maryada_mcp.core.fast_path_parser import Category, DepositRow, classify_fast
from maryada_mcp.core.policy_ir import LedgerFilter, PolicyError
from maryada_mcp.core.signals import cross_check_quarantine, local_signal, recurring_counterparties

NOW = datetime(2026, 6, 22, 12, tzinfo=UTC)
WITHHELD = Category.UNVERIFIED_EXTERNAL_TEXT


def row(**overrides):
    return DepositRow(
        **{
            "timestamp": NOW,
            "paise": 150_000,
            "credit": False,
            "mode": "UPI",
            "narration": "ordinary payment",
            **overrides,
        }
    )


@pytest.mark.parametrize(
    ("flow", "purpose", "tool"),
    [
        ("wealth-overview", "101", "get_wealth_cashflow"),
        ("personal-finance", "102", "get_budget_summary"),
        ("income-verification", "103", "get_income_summary"),
        ("msme-cashflow", "103", "get_cashflow_evidence"),
        ("repayment-monitoring", "104", "get_repayment_summary"),
        ("account-verification", "105", "verify_account_activity"),
    ],
)
def test_flow_mapping_requires_exact_purpose(flow, purpose, tool):
    assert compile_tools(purpose, flow) == (tool,)
    assert compile_tools("101" if purpose != "101" else "103", flow) == ()


@pytest.mark.parametrize(
    ("kind", "operator", "value", "credit", "expected"),
    [
        ("TRANSACTIONTYPE", "=", "CREDIT", True, True),
        ("TRANSACTIONTYPE", "=", "DEBIT", True, False),
        ("TRANSACTIONTYPE", "!=", "DEBIT", False, False),
        ("TRANSACTIONTYPE", "!=", "CREDIT", False, True),
        ("TRANSACTIONTYPE", ">", "CREDIT", False, None),
        ("TRANSACTIONAMOUNT", "=", "CREDIT", True, None),
        ("TRANSACTIONAMOUNT", "=", 200, True, True),
        ("TRANSACTIONAMOUNT", "!=", 200, True, False),
        ("TRANSACTIONAMOUNT", ">", 200, True, False),
        ("TRANSACTIONAMOUNT", ">=", 200, True, True),
        ("TRANSACTIONAMOUNT", "<", 200, True, False),
        ("TRANSACTIONAMOUNT", "<=", 200, True, True),
    ],
)
def test_filters_are_typed_conservative_predicates(kind, operator, value, credit, expected):
    condition = LedgerFilter(kind=kind, operator=operator, value=value)
    if expected is None:
        with pytest.raises(PolicyError, match="SCOPE_DENIED"):
            matches_filter(condition, 200, credit)
    else:
        assert matches_filter(condition, 200, credit) is expected


@pytest.mark.parametrize(
    ("bank", "narration"),
    [
        ("HDFC-bank", "NEFT/CR/SALARY"),
        ("SBI", "NEFT-CR-PAYROLL"),
        ("ICICI", "NEFT-CR-SALARY"),
        ("KOTAK", "NEFT/CR/SALARY"),
        ("AXIS", "NEFT CR SALARY"),
    ],
)
def test_cbs_format_aliases_only_normalize_vetted_templates(bank, narration):
    assert (
        classify_fast(row(bank_id=bank, narration=narration, mode="NEFT", credit=True))
        is Category.SALARY_LIKE
    )


@pytest.mark.parametrize(
    ("label", "overrides", "expected"),
    [
        (Category.SALARY_INFLOW, {"credit": True, "paise": 100, "narration": "SALARY"}, WITHHELD),
        (
            Category.SALARY_INFLOW,
            {"credit": True, "bank_signal": "PAYROLL", "rail_kind": "CORPORATE"},
            Category.SALARY_INFLOW,
        ),
        (
            Category.SALARY_INFLOW,
            {"credit": True, "narration": "NEFT SALARY", "mode": "NEFT"},
            Category.SALARY_INFLOW,
        ),
        (
            Category.SALARY_INFLOW,
            {"credit": True, "rail_kind": "P2P", "narration": "NEFT SALARY", "mode": "NEFT"},
            WITHHELD,
        ),
        (Category.SALARY_INFLOW, {"credit": False, "bank_signal": "PAYROLL"}, WITHHELD),
        (
            Category.SALARY_INFLOW,
            {"credit": True, "counterparty_ref": "recurring", "bank_signal": "PAYROLL"},
            Category.SALARY_INFLOW,
        ),
        (Category.SALARY_INFLOW, {"credit": True, "counterparty_ref": "recurring"}, WITHHELD),
        (
            Category.BUSINESS_RECEIPT,
            {"credit": True, "bank_signal": "BUSINESS"},
            Category.BUSINESS_RECEIPT,
        ),
        (Category.BUSINESS_RECEIPT, {"credit": True}, WITHHELD),
        (Category.BUSINESS_RECEIPT, {"credit": False, "bank_signal": "BUSINESS"}, WITHHELD),
        (Category.BOUNCE_OR_PENALTY, {"narration": "NACH RTN"}, Category.BOUNCE_OR_PENALTY),
        (Category.BOUNCE_OR_PENALTY, {"bank_signal": "RETURN"}, Category.BOUNCE_OR_PENALTY),
        (Category.BOUNCE_OR_PENALTY, {"credit": True, "bank_signal": "RETURN"}, WITHHELD),
        (Category.BOUNCE_OR_PENALTY, {}, WITHHELD),
        (
            Category.LOAN_APP_MICRO_REPAYMENT,
            {"bank_signal": "LOAN_APP"},
            Category.LOAN_APP_MICRO_REPAYMENT,
        ),
        (Category.LOAN_APP_MICRO_REPAYMENT, {}, WITHHELD),
        (
            Category.EMI_FORMAL_NBFC_BANK,
            {"bank_signal": "FORMAL_EMI"},
            Category.EMI_FORMAL_NBFC_BANK,
        ),
        (Category.EMI_FORMAL_NBFC_BANK, {}, WITHHELD),
        (
            Category.SPECULATIVE_GAMING_FNO,
            {"bank_signal": "TRADING"},
            Category.SPECULATIVE_GAMING_FNO,
        ),
        (Category.SPECULATIVE_GAMING_FNO, {"credit": True, "bank_signal": "TRADING"}, WITHHELD),
        (Category.SPECULATIVE_GAMING_FNO, {}, WITHHELD),
        (
            Category.CIRCULAR_OR_FAMILY_TRANSFER,
            {"bank_signal": "OWN_TRANSFER"},
            Category.CIRCULAR_OR_FAMILY_TRANSFER,
        ),
        (Category.CIRCULAR_OR_FAMILY_TRANSFER, {}, WITHHELD),
        (Category.CASH_ATM_WITHDRAWAL, {"mode": "ATM"}, Category.CASH_ATM_WITHDRAWAL),
        (Category.CASH_ATM_WITHDRAWAL, {"mode": "ATM", "credit": True}, WITHHELD),
        (Category.CASH_ATM_WITHDRAWAL, {}, WITHHELD),
        (Category.RENT_OR_UTILITY, {"credit": True}, WITHHELD),
        (Category.RENT_OR_UTILITY, {}, Category.RENT_OR_UTILITY),
        (Category.HEALTH_GENERAL, {}, WITHHELD),
    ],
)
def test_corroboration_uses_trusted_fields(label, overrides, expected):
    assert (
        cross_check_quarantine(row(**overrides), label, "msme-cashflow", frozenset({"recurring"}))
        is expected
    )


def test_recurrence_requires_large_credits_in_separate_months():
    rows = tuple(
        row(timestamp=NOW.replace(month=month), credit=True, counterparty_ref="recurring")
        for month in (2, 3, 4)
    )
    assert recurring_counterparties(rows[:2]) == frozenset()
    assert recurring_counterparties(
        rows
        + (
            row(credit=False, counterparty_ref="unverified"),
            row(credit=True, counterparty_ref="small", paise=100),
        )
    ) == frozenset({"recurring"})


@pytest.mark.parametrize(
    ("flow", "fields", "label"),
    [
        ("account-verification", {}, WITHHELD),
        ("income-verification", {"narration": "school fee"}, Category.SENSITIVE_REDACTED),
        (
            "msme-cashflow",
            {"document_text": "clinical hospital fee"},
            Category.DISCRETIONARY_NON_CREDIT,
        ),
        ("msme-cashflow", {"narration": "political donation"}, Category.DISCRETIONARY_NON_CREDIT),
        ("msme-cashflow", {"narration": "school fee", "credit": True}, WITHHELD),
        ("personal-finance", {"narration": "oncology fee"}, Category.HEALTH_GENERAL),
        ("personal-finance", {"narration": "school fee"}, Category.EDUCATION_GENERAL),
        ("personal-finance", {"narration": "मंदिर दान"}, Category.DONATION_GENERAL),
        ("personal-finance", {"narration": "political donation"}, Category.DISCRETIONARY_OTHER),
        ("personal-finance", {"narration": "hospital refund", "credit": True}, WITHHELD),
        ("repayment-monitoring", {"narration": "NACH RTN"}, Category.BOUNCE_OR_PENALTY),
        (
            "wealth-overview",
            {"credit": True, "narration": "NEFT SALARY", "mode": "NEFT"},
            Category.INCOME,
        ),
        (
            "msme-cashflow",
            {"credit": True, "narration": "NEFT SALARY", "mode": "NEFT"},
            Category.SALARY_INFLOW,
        ),
        ("personal-finance", {"narration": "NACH EMI", "mode": "NACH"}, Category.EMI_AND_DEBT),
        ("msme-cashflow", {"narration": "NACH EMI", "mode": "NACH"}, Category.EMI_FORMAL_NBFC_BANK),
        (
            "msme-cashflow",
            {"narration": "ATM CASH WITHDRAWAL", "mode": "ATM"},
            Category.CASH_ATM_WITHDRAWAL,
        ),
        ("personal-finance", {"narration": ""}, WITHHELD),
        ("personal-finance", {"narration": "", "document_text": "purchase"}, None),
    ],
)
def test_flow_specific_local_categories(flow, fields, label):
    assert local_signal(row(**fields), flow) is label


def test_personal_finance_credit_direction():
    assert (
        cross_check_quarantine(row(), Category.INCOME, "personal-finance", frozenset()) is WITHHELD
    )
    assert (
        cross_check_quarantine(row(credit=True), Category.INCOME, "personal-finance", frozenset())
        is Category.INCOME
    )

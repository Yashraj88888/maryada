import hashlib
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ElicitResult

from maryada_mcp.adapters.model_client import validate_model
from maryada_mcp.adapters.rebit_aa import StatementImport, validate_contract
from maryada_mcp.core.policy_ir import DateWindow, PolicyError, iso_utc
from maryada_mcp.gateway.mcp_server import create_app
from maryada_mcp.gateway.quarantine import extraction_schema
from maryada_mcp.gateway.telemetry import sanitize_span


@pytest.mark.asyncio
async def test_native_step_up_with_signed_bsa_and_bound_statement(institution):
    gateway = institution.gateway
    await gateway.consent(institution.consent(flow="msme-cashflow").encode())
    await gateway.notification(institution.status().encode())
    await gateway.fetch(institution.fetch().encode())
    date = (institution.end - timedelta(days=1)).isoformat()
    window = {"start": institution.start.isoformat(), "end": institution.end.isoformat()}
    payload = {
        "adapter_id": "verified-bsa",
        "currency": "INR",
        "coverage": window,
        "rows": [
            {
                "transaction_id": "txn1",
                "direction": "DEBIT",
                "timestamp": date,
                "paise": 125000,
                "mode": "NACH",
                "narration": "verified repayment",
                "bank_signal": "LOAN_APP",
            },
            {
                "transaction_id": "txn2",
                "direction": "DEBIT",
                "timestamp": date,
                "paise": 2000,
                "mode": "UPI",
                "narration": "ordinary payment",
            },
        ],
    }
    document = {
        "transaction_id": "txn2",
        "source": "gst_invoice_text",
        "text": "school fee invoice",
    }
    await gateway.statement(institution.statement(bsa=payload, documents=(document,)).encode())
    policy = gateway.state.session_policy("consent-one", "fiu")
    token = gateway.settings.issue(
        "consent-one", "fiu", 10, tools=policy.allowed_tools, native_approval=True
    )
    questions = []

    async def approve(_context, params):
        questions.append(params.message)
        return ElicitResult(action="accept", content={"approved": True})

    app = create_app(gateway)
    base = "http://localhost:8000"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            base_url=base,
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {token}"},
        ) as http,
        Client(
            streamable_http_client(base + "/mcp", http_client=http), elicitation_callback=approve
        ) as mcp,
    ):
        tools = (await mcp.list_tools()).tools
        assert len(tools) == 1 and tools[0].name == "get_cashflow_evidence"
        assert set(tools[0].input_schema["properties"]) == {"start", "end"}
        forged = await mcp.call_tool(tools[0].name, {**window, "approved": True})
        assert forged.is_error and not questions
        result = await mcp.call_tool(tools[0].name, window)
        assert not result.is_error, result.content
        assert len(questions) == 1 and window["start"] in questions[0]
        data = result.structured_content["result"]
        assert [item["category"] for item in data["buckets"]] == [
            "DISCRETIONARY_NON_CREDIT",
            "LOAN_APP_MICRO_REPAYMENT",
        ]
        assert "school" not in str(data) and "txn1" not in str(data)
        frozen = await mcp.list_tools()
        gateway.state.set_suspension(True)
        assert (await mcp.list_tools()).tools == frozen.tools
        denied = await mcp.call_tool(tools[0].name, window)
        assert denied.is_error and "GATEWAY_SUSPENDED" in str(denied.content)
        assert len(questions) == 1


@pytest.mark.asyncio
async def test_filtered_statement_and_fetch_preapproval(institution):
    gateway = institution.gateway
    await gateway.consent(
        institution.consent(
            DataFilter=[
                {"type": "TRANSACTIONTYPE", "operator": "=", "value": "CREDIT"},
                {"type": "TRANSACTIONAMOUNT", "operator": ">=", "value": "1000.00"},
            ]
        ).encode()
    )
    await gateway.notification(institution.status().encode())
    with pytest.raises(PolicyError, match="FETCH_AUTHORIZATION_REQUIRED"):
        await gateway.statement(institution.statement(fetch_id="unreserved").encode())
    assert await gateway.fetch(institution.fetch().encode())
    assert not await gateway.fetch(institution.fetch().encode())
    await gateway.statement(institution.statement().encode())
    token = gateway.settings.issue("consent-one", "fiu", 10, tools=("get_income_summary",))
    session = gateway.settings.verify_session(token)
    dates = DateWindow(start=institution.start, end=institution.end)
    assert gateway.state.read_report(session, dates).status == "approval_required"
    (challenge,) = gateway.state.approvals(datetime.now(UTC))
    gateway.state.decide(challenge["id"], True, datetime.now(UTC))
    evidence = gateway.state.read_report(session, dates)
    assert evidence.months[0].credit_count == 1
    assert evidence.months[0].observed_credits_paise == 1_250_000


@pytest.mark.asyncio
async def test_expired_delivery_lease_recovers_without_new_fetch(institution):
    gateway = institution.gateway
    state = gateway.state
    await gateway.consent(institution.consent().encode())
    await gateway.notification(institution.status().encode())
    assert await gateway.fetch(institution.fetch().encode())
    signed = institution.statement().encode()
    identity, payload = gateway.settings.verifier.verify(signed, "fiu")
    ingest = validate_contract(StatementImport, payload)
    digest = hashlib.sha256(payload).hexdigest()
    _, revision, abandoned = state.reserve(ingest, identity, digest)
    assert abandoned is not None
    with pytest.raises(PolicyError, match="CONFLICT"):
        await gateway.statement(signed)
    with state.transaction() as db:
        db.execute("UPDATE deliveries SET lease_until=?", (iso_utc(datetime.now(UTC)),))
    _, _, replacement = state.reserve(ingest, identity, digest)
    assert replacement and replacement != abandoned
    with pytest.raises(PolicyError, match="CONFLICT"):
        state.commit_statement(ingest, identity, revision, abandoned, (), 0)
    with state.transaction() as db:
        db.execute("UPDATE deliveries SET lease_until=?", (iso_utc(datetime.now(UTC)),))
    assert await gateway.statement(signed)
    assert not await gateway.statement(signed)
    assert not await gateway.fetch(institution.fetch().encode())
    state.set_suspension(True)
    state.set_suspension(False)
    with pytest.raises(PolicyError, match="CONFLICT"):
        await gateway.fetch(institution.fetch().encode())


@pytest.mark.asyncio
async def test_account_verification_cannot_be_repurposed_for_underwriting(institution):
    gateway = institution.gateway
    for raw, failure in (
        (institution.consent("105"), "SCOPE_DENIED"),
        (
            institution.consent("102", flow="personal-finance", consentMode="VIEW"),
            "MODE_UNSUPPORTED",
        ),
    ):
        with pytest.raises(PolicyError, match=failure):
            await gateway.consent(raw.encode())
    await gateway.consent(institution.consent("105", flow="account-verification").encode())
    await gateway.notification(institution.status().encode())
    assert gateway.state.session_policy("consent-one", "fiu").allowed_tools == (
        "verify_account_activity",
    )
    await gateway.fetch(institution.fetch().encode())
    await gateway.statement(institution.statement().encode())
    session = gateway.settings.verify_session(
        gateway.settings.issue(
            "consent-one",
            "fiu",
            10,
            tools=("verify_account_activity",),
        )
    )
    dates = DateWindow(start=institution.start, end=institution.end)
    with pytest.raises(PolicyError, match="SCOPE_DENIED"):
        gateway.state.read_report(session, dates)
    gateway.state.read_report(session, dates, "verify_account_activity")
    (challenge,) = gateway.state.approvals(datetime.now(UTC))
    gateway.state.decide(challenge["id"], True, datetime.now(UTC))
    answer = gateway.state.read_report(session, dates, "verify_account_activity")
    assert answer.observed_activity and answer.verified_accounts == 1 and answer.buckets == ()


def test_distinct_schemas_and_fail_closed_model_pin():
    budget = extraction_schema("personal-finance").model_json_schema()
    credit = extraction_schema("msme-cashflow").model_json_schema()
    assert "HEALTH_GENERAL" in str(budget) and "LOAN_APP_MICRO_REPAYMENT" not in str(budget)
    assert "HEALTH_GENERAL" not in str(credit) and "LOAN_APP_MICRO_REPAYMENT" in str(credit)
    validate_model("anthropic.claude-haiku-5-5", "in.anthropic.claude-haiku-5-5", bedrock=True)
    for unexpected in (None, "claude-sonnet-5"):
        with pytest.raises(PolicyError, match="MODEL_MISMATCH"):
            validate_model(unexpected, "claude-sonnet-5-6")


def test_otel_sink_only_emits_allowlisted_fields():
    event = sanitize_span(
        "maryada.statement",
        {
            "maryada.outcome": "deny",
            "maryada.code": "MODEL_MISMATCH",
            "mcp.session_id": "PRIVATE",
            "exception.message": "RAW",
            "receipt": "SECRET",
        },
        1.0015,
    )
    assert event == {
        "event": "maryada.statement",
        "duration_ms": 1.002,
        "outcome": "deny",
        "code": "MODEL_MISMATCH",
    }
    assert sanitize_span("untrusted span title", {"maryada.outcome": "RAW"}, 0) is None

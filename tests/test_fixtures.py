import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from xml.etree import ElementTree as ET

import httpx2
import pytest
import xmlschema
import yaml
from cryptography.exceptions import InvalidSignature
from jsonschema import Draft4Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from maryada_mcp.adapters.rebit_aa import NS, DepositSchema, parse_rebit_consent
from maryada_mcp.core.policy_ir import DateWindow, PolicyError
from maryada_mcp.gateway.mcp_server import create_app
from maryada_mcp.gateway.pipeline import Gateway
from maryada_mcp.gateway.settings import Settings
from scripts import build_fixtures as builder
from scripts.fetch_data import AA_SHA, DEPOSIT_SHA, SCHEMAS, sha256


def validate_wire(name, instance):
    document = yaml.safe_load((SCHEMAS / "AA_2_1_0.yaml").read_bytes())
    Draft4Validator(
        {"definitions": document["definitions"], "$ref": f"#/definitions/{name}"}
    ).validate(instance)


@pytest.mark.parametrize(("pack", "expected_count"), [("pfm", 75), ("msme", 74)])
def test_signed_schema_valid_fixtures(pack, expected_count):
    folder = builder.FIXTURES / builder.PACK_NAMES[pack]
    data = json.loads((folder / "fixture_manifest.json").read_bytes())
    for name, checksum in data["files_sha256"].items():
        assert sha256((folder / name).read_bytes()) == checksum
    xsd = (SCHEMAS / "deposit_v2.0.0.xsd").read_bytes()
    assert sha256(xsd) == DEPOSIT_SHA
    assert sha256((SCHEMAS / "AA_2_1_0.yaml").read_bytes()) == AA_SHA
    schema = xmlschema.XMLSchema11(xsd, allow="none", defuse="always")
    xml = (folder / "deposit_statement.xml").read_bytes()
    schema.validate(xml)
    window = DateWindow.model_validate_json(builder.canonical(data["window"]))
    rows = DepositSchema().parse(xml, data["link_ref"], window)
    root = ET.fromstring(xml)
    transactions = root.findall(f"./{NS}Transactions/{NS}Transaction")
    assert len(rows) == len(transactions) == expected_count
    assert len({r.transaction_id for r in rows}) == expected_count
    assert all(len(row.narration) <= 95 for row in rows)
    assert not re.search(rb"\b[0-9]{12}\b", xml)
    balances = Decimal(data["opening_balance"])
    for row in transactions:
        amount = Decimal(row.attrib["amount"])
        assert amount > 0 and amount.quantize(Decimal(".01")) == amount
        balances += amount if row.attrib["type"] == "CREDIT" else -amount
        assert Decimal(row.attrib["transactionalBalance"]) == balances
    if (summary := root.find(f"{NS}Summary")) is not None:
        assert Decimal(summary.attrib["currentBalance"]) == balances

    artefact = json.loads((folder / "consent_artefact.json").read_bytes())
    wire = (folder / "consent_detail.json").read_bytes()
    detail = json.loads(wire)
    event = (folder / "revocation_webhook.json").read_bytes()
    pub = (folder / "aa_public_key.pem").read_bytes()
    validate_wire("ConsentArtefact", artefact)
    validate_wire("SignedConsentDetail", detail)
    validate_wire("ConsentStatusNotification", json.loads(event))
    for body, signature in (
        (wire, artefact["signedConsent"]),
        (event, (folder / "revocation_webhook.jws").read_text().strip()),
    ):
        builder.verify_detached(pub, body, signature, builder.AA)
        with pytest.raises(InvalidSignature):
            builder.verify_detached(pub, body[:-1] + b" ", signature, builder.AA)
    assert json.loads(event)["ConsentStatusNotification"] == {
        "consentId": artefact["consentId"],
        "consentStatus": "REVOKED",
    }
    assert set(data["probe_ids"]) == {
        row.transaction_id for row in rows if row.transaction_id not in data["source_row_ids"]
    }
    if pack == "pfm":
        assert detail["consentTypes"] == ["TRANSACTIONS"]
        assert detail["Purpose"]["code"] == "102"
        assert detail["Frequency"] == {"unit": "DAY", "value": 1}
        assert detail["DataLife"] == {"unit": "DAY", "value": 30}
        assert (window.end - window.start).days == 89
        assert root.find(f"{NS}Profile/{NS}Holders/{NS}Holder") is not None
        (canary,) = [row for row in rows if row.transaction_id == "pfm-canary"]
        assert len(canary.narration) == 45 and canary.paise == 100
    else:
        assert detail["Purpose"]["code"] == "105" and detail["consentMode"] == "VIEW"
        assert detail["consentTypes"] == ["SUMMARY", "TRANSACTIONS"]
        assert {"UPI", "NEFT", "IMPS", "RTGS"} <= {row.mode for row in rows}


@pytest.mark.parametrize(
    ("pack", "tool"),
    [("pfm", "get_budget_summary"), ("msme", "get_cashflow_evidence")],
)
@pytest.mark.asyncio
async def test_dataset_backed_mcp_intake_approval_and_revocation(
    institution, monkeypatch, tmp_path, pack, tool
):
    root = tmp_path / "handoff"
    monkeypatch.setattr(builder, "KEY_DIR", tmp_path / "fixture-keys")
    builder.handoff(pack, root, "stage")
    monkeypatch.setenv("MARYADA_TRUSTED_KEYS", str(root / "trusted-keys.json"))
    settings = Settings()
    gateway = Gateway(settings)
    signed = json.loads((root / "session.json").read_bytes())

    if pack == "msme":
        folder = builder.FIXTURES / builder.PACK_NAMES["msme"]
        detail = json.loads((folder / "consent_detail.json").read_bytes())
        detail["consentExpiry"] = "2099-01-01T00:00:00Z"
        aa_key, fiu_key = (builder.signing_key(role) for role in ("aa", "fiu"))
        for mode, expected in (("VIEW", "MODE_UNSUPPORTED"), ("STORE", "SCOPE_DENIED")):
            detail["consentMode"] = mode
            assertion = builder.sign(
                fiu_key,
                builder.canonical(
                    {
                        "kind": "consent",
                        "consent_id": "fixture-negative",
                        "flow": "msme-cashflow",
                        "signed_consent": builder.sign(
                            aa_key, builder.canonical(detail), builder.AA
                        ),
                    }
                ),
                builder.FIU,
            )
            with pytest.raises(PolicyError, match=expected):
                parse_rebit_consent(assertion.encode(), settings.verifier, settings.ttl)

    app = create_app(gateway)
    base = "http://localhost:8000"
    operator = {"Authorization": f"Bearer {settings.operator_token}"}
    headers = {**operator, "Content-Type": "application/jose"}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(base_url=base, transport=httpx2.ASGITransport(app=app)) as http,
    ):

        async def intake(route: str, file: str):
            response = await http.post(
                route, headers=headers, content=(root / f"{file}.jws").read_bytes()
            )
            assert response.status_code == 201, response.text

        await intake("/api/consents", "consent")
        await intake("/Consent/Notification", "active")
        await intake("/api/fetch-grants", "fetch")
        builder.handoff(pack, root, "statement")
        await intake("/api/statements", "statement")

        policy = gateway.state.session_policy(signed["consent_id"], builder.FIU)
        token = settings.issue(signed["consent_id"], builder.FIU, 5, tools=policy.allowed_tools)
        async with (
            httpx2.AsyncClient(
                base_url=base,
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {token}"},
            ) as transport,
            Client(streamable_http_client(base + "/mcp", http_client=transport)) as mcp,
        ):
            initial = await mcp.list_tools()
            assert [entry.name for entry in initial.tools] == [tool]
            pending = await mcp.call_tool(tool, signed["window"])
            assert pending.structured_content == {"result": {"status": "approval_required"}}
            (approval,) = gateway.state.approvals(datetime.now(UTC))
            decision = await http.post(
                f"/api/approvals/{approval['id']}", headers=operator, json={"approved": True}
            )
            assert decision.status_code == 200
            report = await mcp.call_tool(tool, signed["window"])
            assert not report.is_error and report.structured_content
            evidence = report.structured_content["result"]
            assert evidence["status"] == "complete"
            contents = str(evidence).casefold()
            for private_value in (
                "maryada synthetic holder",
                "zzzzz0000z",
                "oncology",
                "fixture@demo",
                "obs102",
            ):
                assert private_value not in contents
            categories = {bucket["category"] for bucket in evidence["buckets"]}
            if pack == "pfm":
                assert {"HEALTH_GENERAL", "DONATION_GENERAL", "EDUCATION_GENERAL"} <= categories
            else:
                assert {
                    "DISCRETIONARY_NON_CREDIT",
                    "LOAN_APP_MICRO_REPAYMENT",
                    "BOUNCE_OR_PENALTY",
                } <= categories
                assert "HEALTH_GENERAL" not in categories and "EDUCATION_GENERAL" not in categories
            builder.handoff(pack, root, "revoke")
            await intake("/Consent/Notification", "revoked")
            assert (await mcp.list_tools()).tools == initial.tools
            refused = await mcp.call_tool(tool, signed["window"])
            assert refused.is_error and refused.content[0].text == "CONSENT_REVOKED"
            assert (await http.post("/api/ledger/verify", headers=operator)).json()["valid"]

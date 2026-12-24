import json

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel
from starlette.testclient import TestClient

from maryada_mcp.adapters.model_client import QuarantineInput
from maryada_mcp.gateway.mcp_server import create_app
from maryada_mcp.gateway.quarantine import Quarantine


class StructuredProvider:
    async def extract(self, items: tuple[QuarantineInput, ...], schema: type[BaseModel]) -> str:
        assert all("school" not in item.remark for item in items)
        return json.dumps(
            {"labels": [{"index": item.index, "category": "ORDINARY"} for item in items]}
        )


def test_http_console_controls(institution):
    gateway = institution.gateway
    with TestClient(create_app(gateway), base_url="http://localhost:8000") as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Consent, enforced." in page.text
        assert page.headers["x-frame-options"] == "DENY"
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/healthz").text == "ok\n"
        assert client.get("/api/activity").status_code == 401
        assert (
            client.get("/", headers={"host": "unapproved.invalid"}).status_code == 422
            or client.get("/", headers={"host": "unapproved.invalid"}).status_code == 403
        )
        operator = {"Authorization": f"Bearer {gateway.settings.operator_token}"}
        data = client.get("/api/activity", headers=operator).json()
        assert data["totals"] == {} and data["events"] == []
        assert client.post("/mcp", json={}).status_code == 401


@pytest.mark.asyncio
async def test_signed_pipeline_with_mcp_and_live_revocation(institution):
    gateway = institution.gateway
    gateway.quarantine = Quarantine(StructuredProvider())
    app = create_app(gateway)
    base_url = "http://localhost:8000"
    operator = {
        "Authorization": f"Bearer {gateway.settings.operator_token}",
        "Content-Type": "application/jose",
    }
    token = gateway.settings.issue("consent-one", "fiu", 10, tools=("get_income_summary",))
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=base_url) as web,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
        ) as mcp_http,
        Client(streamable_http_client(base_url + "/mcp", http_client=mcp_http)) as mcp,
    ):

        async def submit(url, body):
            return await web.post(url, content=body, headers=operator)

        assert [tool.name for tool in (await mcp.list_tools()).tools] == ["get_income_summary"]
        assert (await submit("/api/consents", institution.consent())).status_code == 201
        assert [tool.name for tool in (await mcp.list_tools()).tools] == ["get_income_summary"]
        assert (await submit("/Consent/Notification", institution.status())).status_code == 201
        assert [tool.name for tool in (await mcp.list_tools()).tools] == ["get_income_summary"]
        assert (await submit("/api/fetch-grants", institution.fetch())).status_code == 201
        assert (await submit("/api/statements", institution.statement())).status_code == 201
        assert (await submit("/api/statements", institution.statement())).json()[
            "status"
        ] == "unchanged"
        capped = await submit("/api/fetch-grants", institution.fetch("second"))
        assert capped.json() == {"error": "FETCH_LIMIT"}
        dates = {"start": institution.start.isoformat(), "end": institution.end.isoformat()}
        wrong_scope = await mcp.call_tool("get_budget_summary", dates)
        assert wrong_scope.is_error and wrong_scope.content[0].text == "SCOPE_DENIED"
        malformed = await mcp.call_tool("get_income_summary", {**dates, "unexpected": True})
        assert malformed.is_error and malformed.content[0].text == "INVALID_INPUT"
        awaiting = await mcp.call_tool("get_income_summary", dates)
        assert awaiting.structured_content == {"result": {"status": "approval_required"}}
        activity = (await web.get("/api/activity", headers=operator)).json()
        denied_codes = {
            event["reason"] for event in activity["events"] if event["outcome"] == "deny"
        }
        assert {"SCOPE_DENIED", "INVALID_INPUT"} <= denied_codes
        (challenge,) = activity["approvals"]
        decision = await web.post(
            "/api/approvals/" + challenge["id"], json={"approved": True}, headers=operator
        )
        assert decision.status_code == 200
        result = (await mcp.call_tool("get_income_summary", dates)).structured_content
        assert result
        result = result["result"]
        assert result["status"] == "complete"
        assert result["months"][0]["observed_credits_paise"] == 1252000
        assert result["omitted_rows"] == 1
        assert "school" not in json.dumps(result) and "ordinary local shop" not in json.dumps(
            result
        )
        replay = await mcp.call_tool("get_income_summary", dates)
        assert replay.is_error
        assert (
            await submit("/Consent/Notification", institution.status("REVOKED", 2))
        ).status_code == 201
        assert [tool.name for tool in (await mcp.list_tools()).tools] == ["get_income_summary"]
        denied = await mcp.call_tool("get_income_summary", dates)
        assert denied.is_error
        assert (await web.post("/api/ledger/verify", headers=operator)).json()["valid"]


@pytest.mark.asyncio
async def test_claude_desktop_stdio_launch(institution, monkeypatch):
    import os
    import sys

    from mcp.client.stdio import StdioServerParameters

    gateway = institution.gateway
    await gateway.consent(institution.consent().encode())
    await gateway.notification(institution.status().encode())
    monkeypatch.setenv(
        "MARYADA_MCP_TOKEN",
        gateway.settings.issue("consent-one", "fiu", 5, tools=("get_income_summary",)),
    )
    config = StdioServerParameters(
        command=sys.executable,
        args=["-m", "maryada_mcp.gateway.mcp_server", "stdio"],
        env={name: value for name, value in os.environ.items() if name.startswith("MARYADA_")},
    )
    async with Client(config) as mcp:
        available = await mcp.list_tools()
        assert [entry.name for entry in available.tools] == ["get_income_summary"]
        empty = await mcp.call_tool(
            "get_income_summary",
            {"start": institution.start.isoformat(), "end": institution.end.isoformat()},
        )
        assert empty.is_error and "NO_STATEMENT" in str(empty.content)

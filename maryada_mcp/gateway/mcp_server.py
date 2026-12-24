import argparse
import asyncio
import hmac
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from mcp import MCPError
from mcp.server import MCPServer, ServerRequestContext
from mcp.server.context import CallNext, HandlerResult
from mcp.server.mcpserver import Elicit, Resolve
from mcp.server.request_state import RequestStateSecurity
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ListToolsResult, TextContent
from pydantic import Field, ValidationError
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from maryada_mcp.adapters.rebit_aa import (
    SIGNED_LIMIT,
    ConsentImport,
    FetchRequest,
    RebitConsent,
    StatementImport,
    StatusImport,
    validate_contract,
)
from maryada_mcp.adapters.sqlite_revocation import SQLiteState
from maryada_mcp.core.action_plan import (
    ApprovalChallenge,
    ApprovalRequired,
    EvidenceSummary,
    IncomeSummary,
)
from maryada_mcp.core.policy_ir import (
    TOOL_NAME,
    Contract,
    DateWindow,
    ErrorCode,
    PolicyError,
    SessionBinding,
    ToolName,
)

from .action_gate import human_decision
from .pipeline import Gateway
from .settings import Settings, create_env
from .telemetry import configure_telemetry, span

ERROR_HTTP = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.INVALID_SIGNATURE: 401,
    ErrorCode.SCOPE_DENIED: 403,
    ErrorCode.GATEWAY_SUSPENDED: 503,
    ErrorCode.FETCH_AUTHORIZATION_REQUIRED: 409,
    ErrorCode.CONSENT_UNAVAILABLE: 404,
    ErrorCode.LIMIT_EXCEEDED: 413,
    ErrorCode.NOT_CONFIGURED: 503,
    ErrorCode.STORAGE_UNAVAILABLE: 503,
    ErrorCode.CONFLICT: 409,
    ErrorCode.FETCH_LIMIT: 429,
}
SAFE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
}
BoundSession: ContextVar[SessionBinding | None] = ContextVar("maryada_session", default=None)
TOKEN_ID = re.compile(r"^[A-Za-z0-9_-]{32}$")


class IncomeToolOutput(Contract):
    result: IncomeSummary | ApprovalRequired


class EvidenceToolOutput(Contract):
    result: EvidenceSummary | ApprovalRequired


class SuspensionDecision(Contract):
    suspended: bool


class ApprovalDecision(Contract):
    approved: bool


class ToolArguments(Contract):
    start: Annotated[str, Field(min_length=20, max_length=40)]
    end: Annotated[str, Field(min_length=20, max_length=40)]


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token.isascii() else ""


def operator(request: Request, settings: Settings) -> None:
    token = bearer(request)
    if len(token) > 128 or not hmac.compare_digest(token, settings.operator_token):
        raise PolicyError(ErrorCode.UNAUTHENTICATED)


async def read_limited(request: Request, max_length: int) -> bytes:
    encoded_length = request.headers.get("content-length")
    if encoded_length is not None and (
        not encoded_length.isdecimal() or int(encoded_length) > max_length
    ):
        raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
    body = bytearray()
    try:
        async with asyncio.timeout(10):
            async for part in request.stream():
                if len(body) + len(part) > max_length:
                    raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
                body.extend(part)
    except (ClientDisconnect, TimeoutError) as exc:
        raise PolicyError(ErrorCode.INVALID_INPUT) from exc
    return bytes(body)


def error_response(error: PolicyError) -> JSONResponse:
    headers = dict(SAFE_HEADERS)
    if error.code is ErrorCode.UNAUTHENTICATED:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": error.code.value}, status_code=ERROR_HTTP.get(error.code, 422), headers=headers
    )


def tool_error(code: ErrorCode) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=code.value)], is_error=True)


def build_server(
    gateway: Gateway, *, stdio_session: SessionBinding | None = None
) -> MCPServer[None]:
    @asynccontextmanager
    async def lifetime(_server: MCPServer[None]) -> AsyncIterator[None]:
        async def purge() -> None:
            while True:
                try:
                    await asyncio.to_thread(gateway.state.purge, datetime.now(UTC))
                except PolicyError:
                    logging.getLogger("maryada").warning("retention sweep could not complete")
                await asyncio.sleep(20)

        task = asyncio.create_task(purge())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await gateway.close()

    def session_for(ctx: ServerRequestContext[None]) -> SessionBinding:
        session = (
            gateway.settings.verify_session(bearer(ctx.request))
            if isinstance(ctx.request, Request)
            else stdio_session
        )
        if session is None or session.expires_at <= datetime.now(UTC):
            raise PolicyError(ErrorCode.UNAUTHENTICATED)
        return session

    def principal(ctx: ServerRequestContext[None]) -> str:
        return session_for(ctx).session_id

    async def deny_tool(code: ErrorCode, tool: ToolName | None = None) -> CallToolResult:
        try:
            await gateway.denial("income" if tool == TOOL_NAME else "report", PolicyError(code))
        except PolicyError:
            return tool_error(ErrorCode.STORAGE_UNAVAILABLE)
        return tool_error(code)

    async def scope_tools(ctx: ServerRequestContext[None], call_next: CallNext) -> HandlerResult:
        if ctx.method not in {"tools/list", "tools/call"}:
            return await call_next(ctx)
        try:
            session = session_for(ctx)
        except PolicyError:
            raise MCPError(code=-32001, message="UNAUTHENTICATED") from None
        if ctx.method == "tools/list":
            registered = await server.list_tools()
            return ListToolsResult(
                tools=[tool for tool in registered if tool.name in session.tools]
            )
        params = ctx.params or {}
        if params.get("name") not in session.tools:
            return await deny_tool(ErrorCode.SCOPE_DENIED)
        try:
            ToolArguments.model_validate(params.get("arguments"))
        except ValidationError:
            return await deny_tool(ErrorCode.INVALID_INPUT)
        binding = BoundSession.set(session)
        try:
            result = await call_next(ctx)
            if isinstance(result, CallToolResult) and result.is_error:
                safe = {item.value for item in ErrorCode}
                error = result.content[0] if len(result.content) == 1 else None
                if not isinstance(error, TextContent) or error.text not in safe:
                    return await deny_tool(ErrorCode.INVALID_INPUT)
            return result
        finally:
            BoundSession.reset(binding)

    server = MCPServer[None](
        "Maryada",
        version="0.2.0",
        instructions=(
            "Read only the evidence permitted by the consent. Approval-required results mean the "
            "operator must approve the exact date range in the console before you retry. "
            "Evidence is for human review and cannot authorize a payment, sale, or lending decision."
        ),
        subscriptions=False,
        middleware=[scope_tools],
        lifespan=lifetime,
        request_state_security=RequestStateSecurity(
            keys=[hmac.digest(gateway.settings.session_key, b"maryada-mcp-state-v2", "sha256")],
            ttl=180,
            bind_principal=principal,
        ),
        log_level="ERROR",
    )

    async def execute(
        tool: ToolName,
        start: str,
        end: str,
        *,
        prepare_only: bool = False,
        confirmed_id: str | None = None,
    ) -> IncomeSummary | EvidenceSummary | ApprovalRequired | ApprovalChallenge | CallToolResult:
        session = BoundSession.get()
        if session is None:
            raise MCPError(code=-32001, message="UNAUTHENTICATED")
        try:
            with span("income"):
                window = DateWindow(
                    start=datetime.fromisoformat(start), end=datetime.fromisoformat(end)
                )
                return await asyncio.to_thread(
                    gateway.state.read_report,
                    session,
                    window,
                    tool,
                    prepare_only=prepare_only,
                    confirmed_id=confirmed_id,
                )
        except ValueError:
            return await deny_tool(ErrorCode.INVALID_INPUT, tool)
        except PolicyError as error:
            return await deny_tool(error.code, tool)

    def output(message: IncomeToolOutput | EvidenceToolOutput) -> CallToolResult:
        return CallToolResult(
            content=[TextContent(type="text", text=message.model_dump_json())],
            structured_content=message.model_dump(),
        )

    @server.tool()
    async def get_income_summary(
        start: str, end: str
    ) -> Annotated[CallToolResult, IncomeToolOutput]:
        """Return monthly credit evidence within the consented ISO 8601 date-time range."""
        result = await execute(TOOL_NAME, start, end)
        if isinstance(result, CallToolResult):
            return result
        if isinstance(result, (IncomeSummary, ApprovalRequired)):
            return output(IncomeToolOutput(result=result))
        return tool_error(ErrorCode.STORAGE_UNAVAILABLE)

    async def report(
        tool: ToolName, start: str, end: str, confirmed_id: str | None = None
    ) -> CallToolResult:
        result = await execute(tool, start, end, confirmed_id=confirmed_id)
        if isinstance(result, CallToolResult):
            return result
        if isinstance(result, (EvidenceSummary, ApprovalRequired)):
            return output(EvidenceToolOutput(result=result))
        return tool_error(ErrorCode.STORAGE_UNAVAILABLE)

    @server.tool()
    async def get_budget_summary(
        start: str, end: str
    ) -> Annotated[CallToolResult, EvidenceToolOutput]:
        """Return coarse monthly personal-finance buckets within the consented date range."""
        return await report("get_budget_summary", start, end)

    @server.tool()
    async def get_wealth_cashflow(
        start: str, end: str
    ) -> Annotated[CallToolResult, EvidenceToolOutput]:
        """Return coarse wealth cash flow without trading or selling."""
        return await report("get_wealth_cashflow", start, end)

    @server.tool()
    async def get_repayment_summary(
        start: str, end: str
    ) -> Annotated[CallToolResult, EvidenceToolOutput]:
        """Return repayment monitoring buckets for authorized human review."""
        return await report("get_repayment_summary", start, end)

    @server.tool()
    async def verify_account_activity(
        start: str, end: str
    ) -> Annotated[CallToolResult, EvidenceToolOutput]:
        """Verify observed activity within scope without disclosing transaction values."""
        return await report("verify_account_activity", start, end)

    def needs_native_confirmation() -> bool:
        session = BoundSession.get()
        return bool(session and session.native_approval)

    async def native_plan(start: str, end: str) -> ApprovalChallenge | CallToolResult | None:
        if not needs_native_confirmation():
            return None
        prepared = await execute("get_cashflow_evidence", start, end, prepare_only=True)
        if isinstance(prepared, (ApprovalChallenge, CallToolResult)):
            return prepared
        return tool_error(ErrorCode.STORAGE_UNAVAILABLE)

    async def confirm_native(
        plan: Annotated[ApprovalChallenge | CallToolResult | None, Resolve(native_plan)],
    ) -> ApprovalDecision | Elicit[ApprovalDecision]:
        if isinstance(plan, ApprovalChallenge) and plan.state == "pending":
            return Elicit(
                f"Approve release of MSME cash-flow evidence from {plan.plan.window.start.isoformat()} "
                f"through {plan.plan.window.end.isoformat()}? Review reference {plan.id}.",
                ApprovalDecision,
            )
        return ApprovalDecision(approved=isinstance(plan, ApprovalChallenge))

    @server.tool()
    async def get_cashflow_evidence(
        start: str,
        end: str,
        plan: Annotated[ApprovalChallenge | CallToolResult | None, Resolve(native_plan)],
        decision: Annotated[ApprovalDecision, Resolve(confirm_native)],
    ) -> Annotated[CallToolResult, EvidenceToolOutput]:
        """Return consented MSME cash-flow evidence and corroborated financial signals."""
        if isinstance(plan, CallToolResult):
            return plan
        if plan is not None and not decision.approved:
            return await deny_tool(ErrorCode.APPROVAL_DENIED)
        return await report("get_cashflow_evidence", start, end, plan.id if plan else None)

    async def signed_request(
        request: Request,
        operation: Literal["consent", "statement", "status", "fetch"],
        func: Callable[[bytes], Coroutine[object, object, bool]],
        limit: int,
    ) -> Response:
        try:
            supplied = bearer(request)
            ingestion = gateway.settings.ingress_token
            if not (
                ingestion and len(supplied) <= 128 and hmac.compare_digest(supplied, ingestion)
            ):
                operator(request, gateway.settings)
            if (
                request.headers.get("content-type", "").split(";", 1)[0].strip()
                != "application/jose"
            ):
                raise PolicyError(ErrorCode.INVALID_INPUT)
            accepted = await func(await read_limited(request, limit))
            return JSONResponse(
                {"status": "accepted" if accepted else "unchanged"},
                status_code=201 if accepted else 200,
                headers=SAFE_HEADERS,
            )
        except PolicyError as error:
            if error.code not in {ErrorCode.UNAUTHENTICATED, ErrorCode.INVALID_SIGNATURE}:
                try:
                    await gateway.denial(operation, error)
                except PolicyError as storage_error:
                    return error_response(storage_error)
            return error_response(error)

    async def consent(request: Request) -> Response:
        return await signed_request(request, "consent", gateway.consent, 160_000)

    async def fetch(request: Request) -> Response:
        return await signed_request(request, "fetch", gateway.fetch, 16_384)

    async def suspend(request: Request) -> Response:
        try:
            operator(request, gateway.settings)
            decision = validate_contract(SuspensionDecision, await read_limited(request, 256))
            await asyncio.to_thread(gateway.state.set_suspension, decision.suspended)
            return JSONResponse({"suspended": decision.suspended}, headers=SAFE_HEADERS)
        except PolicyError as error:
            return error_response(error)

    async def statement(request: Request) -> Response:
        return await signed_request(request, "statement", gateway.statement, SIGNED_LIMIT)

    async def notification(request: Request) -> Response:
        return await signed_request(request, "status", gateway.notification, 16_384)

    async def activity(request: Request) -> Response:
        try:
            operator(request, gateway.settings)
            now = datetime.now(UTC)
            data = await asyncio.to_thread(gateway.state.view, now)
            data["approvals"] = await asyncio.to_thread(gateway.state.approvals, now)
            data["provider"] = gateway.settings.model_backend
            return JSONResponse(data, headers=SAFE_HEADERS)
        except PolicyError as error:
            return error_response(error)

    async def verify(request: Request) -> Response:
        try:
            operator(request, gateway.settings)
            valid, size, head = await asyncio.to_thread(gateway.state.verify)
            return JSONResponse(
                {"valid": valid, "entries": size, "head": head}, headers=SAFE_HEADERS
            )
        except PolicyError as error:
            return error_response(error)

    async def approve(request: Request) -> Response:
        try:
            operator(request, gateway.settings)
            identifier = request.path_params["challenge_id"]
            if not TOKEN_ID.fullmatch(identifier):
                raise PolicyError(ErrorCode.INVALID_INPUT)
            answer = validate_contract(ApprovalDecision, await read_limited(request, 256))
            await asyncio.to_thread(
                human_decision, gateway.state, identifier, approved=answer.approved
            )
            return JSONResponse({"status": "recorded"}, headers=SAFE_HEADERS)
        except PolicyError as error:
            return error_response(error)

    async def health(_request: Request) -> Response:
        return Response("ok\n", media_type="text/plain", headers=SAFE_HEADERS)

    async def index(_request: Request) -> Response:
        return asset("index.html", "text/html")

    async def style(_request: Request) -> Response:
        return asset("style.css", "text/css")

    async def script(_request: Request) -> Response:
        return asset("app.js", "text/javascript")

    server.custom_route("/api/consents", methods=["POST"])(consent)
    server.custom_route("/api/statements", methods=["POST"])(statement)
    server.custom_route("/api/fetch-grants", methods=["POST"])(fetch)
    server.custom_route("/api/control/suspension", methods=["POST"])(suspend)
    server.custom_route("/Consent/Notification", methods=["POST"])(notification)
    server.custom_route("/api/activity", methods=["GET"])(activity)
    server.custom_route("/api/ledger/verify", methods=["POST"])(verify)
    server.custom_route("/api/approvals/{challenge_id}", methods=["POST"])(approve)
    server.custom_route("/healthz", methods=["GET"])(health)
    server.custom_route("/", methods=["GET"])(index)
    server.custom_route("/assets/style.css", methods=["GET"])(style)
    server.custom_route("/assets/app.js", methods=["GET"])(script)
    return server


def asset(name: str, content_type: str) -> Response:
    return Response(
        files("maryada_mcp.web").joinpath(name).read_bytes(),
        media_type=content_type,
        headers=SAFE_HEADERS,
    )


def create_app(gateway: Gateway) -> Starlette:
    server = build_server(gateway)
    app = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        max_request_body_size=16_384,
        transport_security=TransportSecuritySettings(
            allowed_hosts=gateway.settings.hosts,
            allowed_origins=gateway.settings.origins,
        ),
    )

    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host", "")
        if not any(
            host == value or value.endswith(":*") and host.startswith(value[:-1])
            for value in gateway.settings.hosts
        ):
            return error_response(PolicyError(ErrorCode.SCOPE_DENIED))
        if request.url.path == "/mcp":
            try:
                gateway.settings.verify_session(bearer(request))
            except PolicyError as error:
                return error_response(error)
        response = await call_next(request)
        for name, value in SAFE_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="maryada")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="Create independent local secrets")
    setup.add_argument("--file", type=Path, default=Path(".env"))
    commands.add_parser("schemas", help="Print AA and FIU intake JSON schemas")
    commands.add_parser("serve", help="Run the dashboard, FIU ingestion, and HTTP MCP")
    commands.add_parser("stdio", help="Run MCP for Claude Desktop using MARYADA_MCP_TOKEN")
    issue = commands.add_parser("issue-token", help="Issue a short-lived, consent-bound MCP token")
    issue.add_argument("--consent-id", required=True)
    issue.add_argument("--fiu-id", required=True)
    issue.add_argument("--minutes", type=int, default=15)
    issue.add_argument(
        "--native-approval",
        action="store_true",
        help="MSME sessions on an institution-approved human-elicitation host",
    )
    verify = commands.add_parser(
        "verify-ledger", help="Check receipt integrity against an optional trusted head"
    )
    verify.add_argument("--head")
    verify.add_argument("--sequence", type=int)
    args = parser.parse_args()
    try:
        if args.command == "setup":
            create_env(args.file)
            print(f"Created {args.file} with local secrets.")
            return
        if args.command == "schemas":
            contracts = (ConsentImport, RebitConsent, StatusImport, FetchRequest, StatementImport)
            print(
                json.dumps(
                    {item.__name__: item.model_json_schema() for item in contracts}, indent=2
                )
            )
            return
        settings = Settings()
        if args.command == "issue-token":
            state = SQLiteState(settings.db, settings.encryption_key, settings.receipt_key)
            policy = state.session_policy(args.consent_id, args.fiu_id)
            if args.native_approval and policy.flow != "msme-cashflow":
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            print(
                settings.issue(
                    args.consent_id,
                    args.fiu_id,
                    args.minutes,
                    tools=policy.allowed_tools,
                    native_approval=args.native_approval,
                )
            )
            return
        gateway = Gateway(settings)
        if os.environ.get("MARYADA_TRACE_STDERR") == "1":
            configure_telemetry()
        for logger in ("mcp", "httpx", "httpx2", "anthropic", "botocore", "urllib3"):
            library_logger = logging.getLogger(logger)
            library_logger.addHandler(logging.NullHandler())
            library_logger.propagate = False
            library_logger.disabled = True
        if args.command == "verify-ledger":
            valid, count, head = gateway.state.verify(args.head, args.sequence)
            print(f"{'valid' if valid else 'invalid'} {count} {head}")
            raise SystemExit(0 if valid else 1)
        if args.command == "stdio":
            session = settings.verify_session(os.environ.get("MARYADA_MCP_TOKEN", ""))
            build_server(gateway, stdio_session=session).run()
        else:
            uvicorn.run(
                create_app(gateway),
                host=settings.bind,
                port=settings.port,
                proxy_headers=False,
                access_log=False,
                workers=1,
                limit_concurrency=64,
                timeout_keep_alive=5,
            )
    except FileExistsError:
        parser.exit(1, "Configuration already exists. Existing secrets were preserved.\n")
    except (ValueError, OSError, ImportError, PolicyError) as error:
        reason = error.code.value if isinstance(error, PolicyError) else "CHECK_CONFIGURATION"
        parser.exit(1, f"Maryada could not start: {reason}\n")


if __name__ == "__main__":
    main()

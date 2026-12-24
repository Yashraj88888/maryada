import argparse
import asyncio
import json
import os
from datetime import datetime
from typing import cast
from urllib.parse import urlparse

import httpx2
from anthropic import AsyncAnthropic
from anthropic.types import ContentBlockParam, MessageParam, ToolParam
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from maryada_mcp.adapters.model_client import validate_model
from maryada_mcp.core.policy_ir import DateWindow, PolicyError

MODEL = "claude-sonnet-5-6"


def validate_destination(url: str) -> None:
    endpoint = urlparse(url)
    if (
        endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
        or endpoint.scheme != "https"
        and (
            endpoint.scheme != "http" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise SystemExit("Use the local dashboard endpoint or an approved HTTPS MCP URL.")


def result_status(result: CallToolResult) -> str:
    if result.is_error:
        return "denied"
    value = (result.structured_content or {}).get("result", {}).get("status")
    return value if isinstance(value, str) else "unavailable"


async def approve_and_read(
    mcp: Client,
    tool: str,
    arguments: dict[str, str],
) -> CallToolResult:
    result = await mcp.call_tool(tool, arguments)
    if result_status(result) == "approval_required":
        await asyncio.to_thread(
            input,
            "Review the scope in the operator console, then press Enter to retry the same request. ",
        )
        result = await mcp.call_tool(tool, arguments)
    return result


async def demo(url: str, token: str, dates: DateWindow, *, claude: bool) -> None:
    validate_destination(url)
    args = {"start": dates.start.isoformat(), "end": dates.end.isoformat()}
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=10) as http,
        Client(streamable_http_client(url, http_client=http)) as mcp,
    ):
        manifest = (await mcp.list_tools()).tools
        if len(manifest) != 1:
            raise SystemExit("Issue a token with exactly one authorized tool.")
        entry = manifest[0]
        print("Conversation tool", entry.name)
        if not claude:
            result = await approve_and_read(mcp, entry.name, args)
            print("Release", result_status(result))
            if result_status(result) != "complete":
                raise SystemExit(1)
            return

        # The application owns dispatch. Responses from any other model cannot trigger a tool call.
        tools: list[ToolParam] = [
            {
                "name": entry.name,
                "description": entry.description or "",
                "input_schema": entry.input_schema,
            }
        ]
        system = (
            "Use only the consent-bound Maryada read tool. Request the exact authorized dates. "
            "Use the result as financial evidence for human review. Do not infer private attributes or make a decision."
        )
        history: list[MessageParam] = [
            {
                "role": "user",
                "content": f"Request evidence using this date range: {json.dumps(args)}",
            }
        ]
        async with AsyncAnthropic(max_retries=0, timeout=45) as provider:
            first = await provider.messages.create(
                model=MODEL,
                max_tokens=1500,
                system=system,
                messages=history,
                tools=tools,
                tool_choice={"type": "auto"},
            )
            validate_model(first.model, MODEL)
            calls = [block for block in first.content if block.type == "tool_use"]
            if first.stop_reason != "tool_use" or len(calls) != 1:
                raise SystemExit("Claude did not request exactly one authorized read.")
            call = calls[0]
            if (
                call.name != entry.name
                or not isinstance(call.input, dict)
                or set(call.input) != {"start", "end"}
            ):
                raise SystemExit("Claude requested a tool call outside this session.")
            start, end = call.input["start"], call.input["end"]
            if not isinstance(start, str) or not isinstance(end, str):
                raise SystemExit("Claude requested an invalid date range.")
            try:
                requested = DateWindow(
                    start=datetime.fromisoformat(start),
                    end=datetime.fromisoformat(end),
                )
            except (ValueError, TypeError) as exc:
                raise SystemExit("Claude requested an invalid date range.") from exc
            if requested != dates:
                raise SystemExit("Claude changed the authorized date range.")
            result = await approve_and_read(mcp, entry.name, args)
            state = result_status(result)
            print("Release", state)
            if state != "complete":
                raise SystemExit(1)
            replay = cast(
                "list[ContentBlockParam]",
                [block.model_dump(mode="json", exclude_unset=True) for block in first.content],
            )
            history.extend(
                [
                    {"role": "assistant", "content": replay},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": call.id,
                                "content": json.dumps(result.structured_content),
                            }
                        ],
                    },
                ]
            )
            final = await provider.messages.create(
                model=MODEL,
                max_tokens=1500,
                system=system,
                messages=history,
                tools=tools,
                tool_choice={"type": "auto"},
            )
            validate_model(final.model, MODEL)
            print("Claude result", final.stop_reason)
            if final.stop_reason != "end_turn":
                raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000/mcp")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--claude", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("MARYADA_MCP_TOKEN")
    if not token:
        parser.exit(2, "Set a short-lived MARYADA_MCP_TOKEN.\n")
    try:
        dates = DateWindow(
            start=datetime.fromisoformat(args.start), end=datetime.fromisoformat(args.end)
        )
        asyncio.run(demo(args.url, token, dates, claude=args.claude))
    except ValueError:
        parser.exit(2, "Use two ordered timezone-bearing ISO 8601 date-times.\n")
    except PolicyError as error:
        parser.exit(1, error.code.value + "\n")


if __name__ == "__main__":
    main()

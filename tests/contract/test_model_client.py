import json

import httpx2 as httpx
import pytest
from anthropic import AsyncAnthropic

from maryada_mcp.adapters.model_client import (
    AnthropicModelClient,
    BedrockModelClient,
    QuarantineInput,
)
from maryada_mcp.gateway.quarantine import QuarantineBatch


@pytest.mark.asyncio
async def test_direct_anthropic_sends_structured_zero_tool_request():
    def endpoint(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/v1/messages"
        assert body["model"] == "claude-haiku-5-5"
        assert "tools" not in body and "tool_choice" not in body
        assert body["output_config"]["format"]["type"] == "json_schema"
        return httpx.Response(
            200,
            json={
                "id": "msg_local_contract",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "content": [
                    {"type": "text", "text": '{"labels":[{"index":0,"category":"ORDINARY"}]}'}
                ],
                "usage": {"input_tokens": 12, "output_tokens": 8},
            },
        )

    usage = []
    provider = AnthropicModelClient(
        "test-value", "claude-haiku-5-5", 1.2, on_usage=lambda i, o: usage.append((i, o))
    )
    await provider.close()
    provider.client = AsyncAnthropic(
        api_key="test-value",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(endpoint)),
    )
    try:
        raw = await provider.extract(
            (QuarantineInput(index=0, remark="vaulted <ID>"),), QuarantineBatch
        )
        assert QuarantineBatch.model_validate_json(raw).labels[0].index == 0
        assert usage == [(12, 8)]
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_bedrock_wired_to_india_profile_and_no_tools(monkeypatch):
    import io

    import boto3

    class Runtime:
        def invoke_model(self, **kwargs):
            assert kwargs["modelId"] == "in.anthropic.claude-haiku-5-5"
            request = json.loads(kwargs["body"])
            assert "tools" not in request and "tool_choice" not in request
            assert request["output_config"]["format"]["type"] == "json_schema"
            return {
                "body": io.BytesIO(
                    json.dumps(
                        {
                            "model": "claude-haiku-5-5",
                            "stop_reason": "end_turn",
                            "content": [
                                {
                                    "type": "text",
                                    "text": '{"labels":[{"index":0,"category":"EMI"}]}',
                                }
                            ],
                            "usage": {"input_tokens": 12, "output_tokens": 8},
                        }
                    ).encode()
                )
            }

        def close(self):
            return None

    def create(name, *, region_name, config):
        assert name == "bedrock-runtime" and region_name == "ap-south-2"
        assert config.retries["total_max_attempts"] == 1
        return Runtime()

    monkeypatch.setattr(boto3, "client", create)
    with pytest.raises(ValueError, match="India"):
        BedrockModelClient("us-east-1", "in.anthropic.claude-haiku-5-5", 1.2)
    with pytest.raises(ValueError, match="India"):
        BedrockModelClient("ap-south-1", "global.anthropic.claude-haiku-5-5", 1.2)
    provider = BedrockModelClient("ap-south-2", "in.anthropic.claude-haiku-5-5", 1.2)
    raw = await provider.extract((QuarantineInput(index=0, remark="vaulted"),), QuarantineBatch)
    assert json.loads(raw)["labels"][0]["category"] == "EMI"
    await provider.close()


@pytest.mark.live_api
@pytest.mark.asyncio
async def test_configured_live_quarantine_endpoint():
    import os

    backend = os.environ.get("MARYADA_MODEL_BACKEND")
    if backend == "anthropic":
        provider = AnthropicModelClient(os.environ["ANTHROPIC_API_KEY"], "claude-haiku-5-5", 10)
    else:
        assert backend == "bedrock", "select a configured live provider"
        provider = BedrockModelClient(os.environ["AWS_REGION"], "in.anthropic.claude-haiku-5-5", 10)
    try:
        result = await provider.extract(
            (QuarantineInput(index=0, remark="ordinary purchase"),), QuarantineBatch
        )
        assert QuarantineBatch.model_validate_json(result).labels[0].index == 0
    finally:
        await provider.close()

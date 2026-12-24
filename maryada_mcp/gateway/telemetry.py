import json
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Literal

from maryada_mcp.core.policy_ir import ErrorCode, PolicyError

Stage = Literal["consent", "status", "statement", "income", "approval"]
SERVICE_SPANS = {
    "maryada.consent",
    "maryada.status",
    "maryada.statement",
    "maryada.income",
    "maryada.approval",
}
PROTOCOL_SPANS = {"tools/list", "tools/call", "server/discover", "initialize"}
SAFE_OUTCOMES = {"allow", "deny", "error"}


def sanitize_span(
    name: str,
    attributes: Mapping[str, object],
    duration_ms: float,
) -> dict[str, object] | None:
    if name in SERVICE_SPANS:
        event: dict[str, object] = {"event": name, "duration_ms": round(duration_ms, 3)}
        outcome = attributes.get("maryada.outcome")
        if isinstance(outcome, str) and outcome in SAFE_OUTCOMES:
            event["outcome"] = outcome
        code = attributes.get("maryada.code")
        if isinstance(code, str) and code in ErrorCode._value2member_map_:
            event["code"] = code
        return event
    method = attributes.get("mcp.method.name")
    if isinstance(method, str) and method in PROTOCOL_SPANS:
        return {"event": "mcp.request", "method": method, "duration_ms": round(duration_ms, 3)}
    return None


def configure_telemetry() -> None:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

    class ScrubbedExporter(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            for item in spans:
                if item.end_time is None or item.start_time is None:
                    continue
                event = sanitize_span(
                    item.name,
                    item.attributes or {},
                    (item.end_time - item.start_time) / 1_000_000,
                )
                if event is not None:
                    logging.getLogger("maryada.trace").warning("%s", json.dumps(event))
            return SpanExportResult.SUCCESS

    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(ScrubbedExporter(), max_queue_size=512))
    trace.set_tracer_provider(provider)


@contextmanager
def span(stage: Stage) -> Iterator[None]:
    try:
        from opentelemetry import trace
    except ImportError:
        yield
        return
    tracer = trace.get_tracer("maryada")
    with tracer.start_as_current_span(
        "maryada." + stage,
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield
        except PolicyError as exc:
            current.set_attribute("maryada.outcome", "deny")
            current.set_attribute("maryada.code", exc.code.value)
            raise
        except Exception:
            current.set_attribute("maryada.outcome", "error")
            raise
        else:
            current.set_attribute("maryada.outcome", "allow")

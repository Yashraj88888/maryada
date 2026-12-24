import asyncio
from collections.abc import Awaitable, Callable
from enum import Enum
from functools import lru_cache
from types import GenericAlias
from typing import Any

from pydantic import create_model

from maryada_mcp.adapters.model_client import ModelClient, QuarantineInput
from maryada_mcp.core.compiler import INDIA_TIME
from maryada_mcp.core.fast_path_parser import Category, ClassifiedRow, DepositRow
from maryada_mcp.core.pii_vault import vault_remark
from maryada_mcp.core.policy_ir import Contract, ErrorCode, Flow, PolicyError
from maryada_mcp.core.signals import (
    allowed_categories,
    cross_check_quarantine,
    local_signal,
    recurring_counterparties,
)


class QuarantineLabel(Contract):
    index: int
    category: Category


class QuarantineBatch(Contract):
    labels: tuple[QuarantineLabel, ...]


@lru_cache(maxsize=6)
def extraction_schema(flow: Flow) -> type[Contract]:
    enum_factory: Any = Enum
    category = enum_factory(
        "AllowedCategory", {x.value: x.value for x in sorted(allowed_categories(flow))}
    )
    label = create_model(
        "AllowedLabel", __base__=Contract, index=(int, ...), category=(category, ...)
    )
    labels: Any = GenericAlias(tuple, (label, Ellipsis))
    return create_model("AllowedBatch", __base__=Contract, labels=(labels, ...))


class Quarantine:
    def __init__(
        self, client: ModelClient | None, *, timeout: float = 1.2, concurrency: int = 4
    ) -> None:
        self.client = client
        self.timeout = timeout
        self.capacity = asyncio.Semaphore(concurrency)
        self.tasks: set[asyncio.Task[str]] = set()

    async def _extract(self, items: tuple[QuarantineInput, ...], flow: Flow) -> str:
        try:
            if self.client is None:
                return "{}"
            return await self.client.extract(items, extraction_schema(flow))
        finally:
            self.capacity.release()

    def _settled(self, task: asyncio.Task[str]) -> None:
        self.tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def _batch(
        self,
        items: tuple[QuarantineInput, ...],
        validate: Callable[[], Awaitable[None]],
        flow: Flow,
    ) -> dict[int, Category]:
        try:
            async with asyncio.timeout(self.timeout):
                await self.capacity.acquire()
                try:
                    await validate()
                except BaseException:
                    self.capacity.release()
                    raise
                task = asyncio.create_task(self._extract(items, flow))
                self.tasks.add(task)
                task.add_done_callback(self._settled)
                raw = await asyncio.shield(task)
                if len(raw) > 65_536:
                    return {}
                decoded = QuarantineBatch.model_validate_json(raw)
                labels = {label.index: label.category for label in decoded.labels}
                if len(decoded.labels) != len(items) or set(labels) != {
                    item.index for item in items
                }:
                    return {}
                return labels
        except PolicyError:
            raise
        except (TimeoutError, ValueError, OSError, RuntimeError):
            return {}
        except Exception:
            return {}

    async def apply(
        self,
        rows: tuple[DepositRow, ...],
        validate: Callable[[], Awaitable[None]],
        *,
        flow: Flow = "income-verification",
        report: Callable[[ErrorCode], None] | None = None,
        min_salary_paise: int = 100_000,
    ) -> tuple[ClassifiedRow, ...]:
        categories = {
            index: category
            for index, row in enumerate(rows)
            if (category := local_signal(row, flow)) is not None
        }
        unresolved = tuple(
            QuarantineInput(
                index=index,
                remark=vault_remark(row.narration),
                document=vault_remark(row.document_text, 900),
                document_source=row.document_source or "",
            )
            for index, row in enumerate(rows)
            if index not in categories
        )
        if self.client is None:
            unresolved = ()
        batch_size = 35
        labels: dict[int, Category] = {}
        try:
            async with asyncio.timeout(self.timeout):
                for offset in range(0, len(unresolved), batch_size * 4):
                    chunks = tuple(
                        unresolved[start : start + batch_size]
                        for start in range(
                            offset, min(offset + batch_size * 4, len(unresolved)), batch_size
                        )
                    )
                    for batch in await asyncio.gather(
                        *(self._batch(chunk, validate, flow) for chunk in chunks)
                    ):
                        labels.update(batch)
        except TimeoutError:
            pass
        output = []
        recurring = recurring_counterparties(rows, min_salary_paise)
        contradictions = False
        for index, row in enumerate(rows):
            category = categories.get(index, labels.get(index, Category.UNVERIFIED_EXTERNAL_TEXT))
            checked = cross_check_quarantine(row, category, flow, recurring, min_salary_paise)
            contradictions |= checked is not category and category in allowed_categories(flow)
            category = checked
            withheld = category in {Category.SENSITIVE_REDACTED, Category.UNVERIFIED_EXTERNAL_TEXT}
            business_credit = (
                flow == "msme-cashflow" and row.credit and category is Category.BUSINESS_RECEIPT
            )
            output.append(
                ClassifiedRow(
                    timestamp=row.timestamp,
                    credit=row.credit,
                    paise=0 if withheld else row.paise,
                    category=category,
                    template_match=index in categories,
                    recurring_rounded_credit=business_credit
                    and row.counterparty_ref in recurring
                    and row.paise % 100_000 == 0,
                    business_hours_credit=business_credit
                    and 9 <= row.timestamp.astimezone(INDIA_TIME).hour < 21,
                )
            )
        if contradictions and report is not None:
            report(ErrorCode.QUARANTINE_SPOOF_DETECTED)
        return tuple(output)

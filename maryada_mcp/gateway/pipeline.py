import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from time import perf_counter

from maryada_mcp.adapters.bsa import attach_documents
from maryada_mcp.adapters.model_client import AnthropicModelClient, BedrockModelClient
from maryada_mcp.adapters.rebit_aa import (
    DepositSchema,
    FetchRequest,
    StatementImport,
    StatusImport,
    parse_rebit_consent,
    validate_contract,
)
from maryada_mcp.adapters.sqlite_revocation import SQLiteState
from maryada_mcp.core.compiler import matches_filter
from maryada_mcp.core.policy_ir import ErrorCode, PolicyError, RevocationState
from maryada_mcp.core.receipt_ledger import ReceiptDraft
from maryada_mcp.core.revocation_store import ConsentSnapshot

from .quarantine import Quarantine
from .settings import Settings, required
from .telemetry import span


class Gateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.state = SQLiteState(settings.db, settings.encryption_key, settings.receipt_key)
        self.schema = DepositSchema()
        self.client: AnthropicModelClient | BedrockModelClient | None = None
        if settings.model_backend == "anthropic":
            self.client = AnthropicModelClient(
                required("ANTHROPIC_API_KEY"), "claude-haiku-5-5", 1.2
            )
        elif settings.model_backend == "bedrock":
            self.client = BedrockModelClient(
                required("AWS_REGION"), "in.anthropic.claude-haiku-5-5", 1.2
            )
        self.quarantine = Quarantine(self.client)
        self.ingress = asyncio.Semaphore(4)

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()

    async def consent(self, raw: bytes) -> bool:
        with span("consent"):
            consent = await asyncio.to_thread(
                parse_rebit_consent, raw, self.settings.verifier, self.settings.ttl
            )
            return await asyncio.to_thread(self.state.import_consent, consent, datetime.now(UTC))

    async def notification(self, raw: bytes) -> bool:
        with span("status"):
            aa, payload = self.settings.verifier.verify(raw, "aa")
            event = validate_contract(StatusImport, payload)
            now = datetime.now(UTC)
            if (
                event.occurred_at > now
                or event.verified_until <= event.occurred_at
                or event.status is RevocationState.ACTIVE
                and (
                    not now < event.verified_until
                    or event.verified_until
                    > event.occurred_at + timedelta(seconds=self.settings.status_ttl)
                )
            ):
                raise PolicyError(ErrorCode.STALE_STATUS)
            snapshot = ConsentSnapshot.model_validate(event.model_dump(exclude={"fiu_id", "kind"}))
            return await asyncio.to_thread(self.state.apply_status, snapshot, aa, event.fiu_id, now)

    async def fetch(self, raw: bytes) -> bool:
        identity, payload = self.settings.verifier.verify(raw, "fiu")
        request = validate_contract(FetchRequest, payload)
        return await asyncio.to_thread(
            self.state.grant_fetch, request, identity, self.settings.max_fetches
        )

    async def statement(self, raw: bytes) -> bool:
        with span("statement"):
            if self.ingress.locked():
                raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
            async with self.ingress:
                start = perf_counter()
                fiu, payload = await asyncio.to_thread(self.settings.verifier.verify, raw, "fiu")
                ingest = validate_contract(StatementImport, payload)
                digest = hashlib.sha256(payload).hexdigest()
                consent, revision, lease = await asyncio.to_thread(
                    self.state.reserve, ingest, fiu, digest
                )
                if lease is None:
                    return False
                if ingest.bsa is not None:
                    rows = await asyncio.to_thread(ingest.bsa.deposits, ingest.window)
                else:
                    rows = await asyncio.to_thread(
                        self.schema.parse,
                        ingest.statement_bytes(),
                        ingest.link_ref,
                        ingest.window,
                        allow_empty=consent.flow == "account-verification",
                    )
                if ingest.documents and consent.flow not in {"msme-cashflow", "personal-finance"}:
                    raise PolicyError(ErrorCode.SCOPE_DENIED)
                rows = attach_documents(rows, ingest.documents, ingest.attestations)
                rows = tuple(row.model_copy(update={"bank_id": ingest.fip_id}) for row in rows)
                rows = tuple(
                    row
                    for row in rows
                    if all(matches_filter(rule, row.paise, row.credit) for rule in consent.filters)
                )

                def still_valid() -> None:
                    with self.state.transaction() as db:
                        now = datetime.now(UTC)
                        _, snapshot, key, account = self.state.authorize_statement(
                            db, ingest, fiu, now
                        )
                        if snapshot.sequence != revision:
                            raise PolicyError(ErrorCode.STALE_STATUS)
                        self.state.require_delivery(db, key, account, ingest.fetch_id, lease, now)

                async def validate() -> None:
                    await asyncio.to_thread(still_valid)

                findings: list[ErrorCode] = []
                classified = await self.quarantine.apply(
                    rows,
                    validate,
                    flow=consent.flow,
                    report=findings.append,
                    min_salary_paise=consent.min_salary_paise,
                )
                await asyncio.to_thread(
                    self.state.commit_statement,
                    ingest,
                    fiu,
                    revision,
                    lease,
                    classified,
                    round((perf_counter() - start) * 1_000),
                    tuple(findings),
                )
                return True

    async def denial(self, operation: str, error: PolicyError) -> None:
        if operation not in {
            "consent",
            "status",
            "statement",
            "approval",
            "income",
            "fetch",
            "report",
        }:
            return
        await asyncio.to_thread(
            self.state.record,
            ReceiptDraft.model_validate(
                {
                    "timestamp": datetime.now(UTC),
                    "operation": operation,
                    "outcome": "deny",
                    "reason": error.code,
                }
            ),
        )

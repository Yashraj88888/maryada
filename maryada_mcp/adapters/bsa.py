from typing import Annotated

from pydantic import AwareDatetime, Field

from maryada_mcp.core.fast_path_parser import BankSignal, DepositRow, DocumentSource, RailKind
from maryada_mcp.core.policy_ir import Contract, DateWindow, ErrorCode, Identifier, PolicyError

MAX_ROWS = 10_000


class TransactionEvidence(Contract):
    transaction_id: Identifier
    counterparty_ref: Identifier | None = None
    bank_signal: BankSignal | None = None
    rail_kind: RailKind = "UNKNOWN"


class BSARow(TransactionEvidence):
    timestamp: AwareDatetime
    paise: Annotated[int, Field(ge=0, le=999_999_999_999_999)]
    direction: str
    mode: Identifier
    narration: str = Field(max_length=512)

    def deposit(self) -> DepositRow:
        if self.direction not in {"CREDIT", "DEBIT"} or self.mode not in {
            "NEFT",
            "RTGS",
            "IMPS",
            "UPI",
            "NACH",
            "ECS",
            "ATM",
            "CASH",
            "CARD",
            "CHEQUE",
            "ACH",
            "FT",
            "OTHERS",
        }:
            raise PolicyError(ErrorCode.INVALID_INPUT)
        return DepositRow(
            transaction_id=self.transaction_id,
            timestamp=self.timestamp,
            paise=self.paise,
            credit=self.direction == "CREDIT",
            mode=self.mode,
            narration=self.narration,
            bank_signal=self.bank_signal,
            rail_kind=self.rail_kind,
            counterparty_ref=self.counterparty_ref,
        )


class BSAStatement(Contract):
    adapter_id: Identifier
    currency: str
    coverage: DateWindow
    rows: tuple[BSARow, ...] = Field(max_length=MAX_ROWS)

    def deposits(self, requested: DateWindow) -> tuple[DepositRow, ...]:
        if (
            self.currency != "INR"
            or not self.coverage.start <= requested.start <= requested.end <= self.coverage.end
        ):
            raise PolicyError(ErrorCode.SCOPE_DENIED)
        IDs = {row.transaction_id for row in self.rows}
        if len(IDs) != len(self.rows) or any(
            not self.coverage.start <= row.timestamp <= self.coverage.end for row in self.rows
        ):
            raise PolicyError(ErrorCode.INVALID_INPUT)
        return tuple(
            row.deposit() for row in self.rows if requested.start <= row.timestamp <= requested.end
        )


class DocumentEvidence(Contract):
    transaction_id: Identifier
    source: DocumentSource
    text: str = Field(min_length=1, max_length=2000)


def attach_documents(
    rows: tuple[DepositRow, ...],
    documents: tuple[DocumentEvidence, ...],
    attestations: tuple[TransactionEvidence, ...],
) -> tuple[DepositRow, ...]:
    attached = {item.transaction_id: item for item in documents}
    verified = {item.transaction_id: item for item in attestations}
    identities = {row.transaction_id for row in rows}
    if (
        len(attached) != len(documents)
        or len(verified) != len(attestations)
        or not attached.keys() <= identities
        or not verified.keys() <= identities
    ):
        raise PolicyError(ErrorCode.INVALID_INPUT)
    output = []
    for row in rows:
        document = attached.get(row.transaction_id)
        signals = verified.get(row.transaction_id)
        updates: dict[str, object] = {}
        if document is not None:
            updates.update(document_text=document.text, document_source=document.source)
        if signals is not None:
            updates.update(
                counterparty_ref=signals.counterparty_ref,
                bank_signal=signals.bank_signal,
                rail_kind=signals.rail_kind,
            )
        output.append(row.model_copy(update=updates))
    return tuple(output)

import base64
import hashlib
import io
import re
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from typing import Annotated, Literal, TypeVar

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from lxml import etree
from pydantic import AwareDatetime, Field, ValidationError, field_validator, model_validator

from maryada_mcp.core.compiler import INDIA_TIME, compile_tools
from maryada_mcp.core.fast_path_parser import DepositRow
from maryada_mcp.core.policy_ir import (
    AccountRef,
    ConsentIR,
    ConsentMode,
    Contract,
    DateWindow,
    ErrorCode,
    Flow,
    Frequency,
    Identifier,
    LedgerFilter,
    PolicyError,
    RetentionRule,
)
from maryada_mcp.core.revocation_store import ConsentSnapshot

from .bsa import BSAStatement, DocumentEvidence, TransactionEvidence
from .signing import JWSVerifier

XML_LIMIT = 4 * 1024 * 1024
SIGNED_LIMIT = 4 * 1024 * 1024
FETCH_GRANT_TTL_SECONDS = 300
NAMESPACE = "http://api.rebit.org.in/FISchema/deposit"
NS = "{" + NAMESPACE + "}"
T = TypeVar("T", bound=Contract)
MONEY = re.compile(r"[0-9]{1,13}(?:\.[0-9]{1,2})?")


class InstitutionRef(Contract):
    id: Identifier
    type: Literal["FIU"]


class RailWindow(Contract):
    start: AwareDatetime = Field(alias="from")
    end: AwareDatetime = Field(alias="to")

    @field_validator("start", "end", mode="before")
    @classmethod
    def rebit_epoch(cls, value: object) -> object:
        return normalize_rail_time(value)


class RailAccount(Contract):
    fip_id: Identifier = Field(alias="fipId")
    link_ref: Identifier = Field(alias="linkRefNumber")
    fi_type: Literal["DEPOSIT"] = Field(alias="fiType")
    account_type: Identifier | None = Field(alias="accType", default=None)
    masked_account: str | None = Field(alias="maskedAccNumber", default=None, max_length=128)


class Purpose(Contract):
    code: Literal["101", "102", "103", "104", "105"]
    text: str = Field(max_length=1024)
    ref_uri: str | None = Field(alias="refUri", default=None, max_length=512)
    category: dict[str, str] | None = Field(alias="Category", default=None)


class WireFilter(Contract):
    type: Literal["TRANSACTIONAMOUNT", "TRANSACTIONTYPE"]
    operator: Literal["=", "!=", ">", ">=", "<", "<="]
    value: str = Field(min_length=1, max_length=20)

    def compile(self) -> LedgerFilter:
        if self.type == "TRANSACTIONAMOUNT" and MONEY.fullmatch(self.value):
            return LedgerFilter(
                kind=self.type, operator=self.operator, value=int(Decimal(self.value) * 100)
            )
        if self.type == "TRANSACTIONTYPE" and self.operator in {"=", "!="}:
            if self.value in {"CREDIT", "DEBIT"}:
                return LedgerFilter(
                    kind=self.type,
                    operator=self.operator,
                    value="CREDIT" if self.value == "CREDIT" else "DEBIT",
                )
        raise PolicyError(ErrorCode.SCOPE_DENIED)


class RebitConsent(Contract):
    start: AwareDatetime = Field(alias="consentStart")
    expiry: AwareDatetime = Field(alias="consentExpiry")
    mode: ConsentMode = Field(alias="consentMode")
    fetch_type: Literal["ONETIME", "PERIODIC"] = Field(alias="fetchType")
    types: tuple[Literal["PROFILE", "SUMMARY", "TRANSACTIONS"], ...] = Field(alias="consentTypes")
    fi_types: tuple[Literal["DEPOSIT"], ...] = Field(alias="fiTypes")
    consumer: InstitutionRef = Field(alias="DataConsumer")
    accounts: Annotated[tuple[RailAccount, ...], Field(min_length=1, max_length=16)] = Field(
        alias="Accounts"
    )
    purpose: Purpose = Field(alias="Purpose")
    window: RailWindow = Field(alias="FIDataRange")
    data_life: RetentionRule = Field(alias="DataLife")
    frequency: Frequency = Field(alias="Frequency")
    provider: dict[str, str] | None = Field(alias="DataProvider", default=None)
    customer: dict[str, str] | None = Field(alias="Customer", default=None)
    filters: tuple[WireFilter, ...] = Field(alias="DataFilter", default=(), max_length=16)

    @field_validator("start", "expiry", mode="before")
    @classmethod
    def rebit_epoch(cls, value: object) -> object:
        return normalize_rail_time(value)


class ConsentImport(Contract):
    kind: Literal["consent"]
    consent_id: Identifier
    flow: Flow
    min_salary_paise: Annotated[int, Field(ge=100_000, le=10_000_000)] = 100_000
    signed_consent: str = Field(min_length=100, max_length=120_000)


class StatusImport(ConsentSnapshot):
    kind: Literal["status"]
    fiu_id: Identifier


class FetchRequest(Contract):
    kind: Literal["fetch"]
    consent_id: Identifier
    fetch_id: Identifier
    window: DateWindow


class StatementImport(Contract):
    kind: Literal["statement"]
    currency: Literal["INR"]
    consent_id: Identifier
    fip_id: Identifier
    link_ref: Identifier
    fetch_id: Identifier
    fetched_at: AwareDatetime
    window: DateWindow
    xml_base64: str | None = Field(default=None, min_length=1, max_length=(XML_LIMIT * 4 // 3 + 8))
    bsa: BSAStatement | None = None
    documents: tuple[DocumentEvidence, ...] = Field(default=(), max_length=128)
    attestations: tuple[TransactionEvidence, ...] = Field(default=(), max_length=10_000)

    @model_validator(mode="after")
    def choose_source(self) -> "StatementImport":
        if (self.xml_base64 is None) == (self.bsa is None) or (
            self.bsa is not None and self.attestations
        ):
            raise ValueError("exactly one normalized source is required")
        return self

    def statement_bytes(self) -> bytes:
        if self.xml_base64 is None:
            raise PolicyError(ErrorCode.INVALID_XML)
        try:
            raw = base64.b64decode(self.xml_base64, validate=True)
        except ValueError as exc:
            raise PolicyError(ErrorCode.INVALID_XML) from exc
        if not raw or len(raw) > XML_LIMIT:
            raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
        return raw


def validate_contract(contract: type[T], payload: bytes) -> T:
    try:
        return contract.model_validate_json(payload)
    except (ValidationError, ValueError, OverflowError, OSError) as exc:
        raise PolicyError(ErrorCode.INVALID_INPUT) from exc


def parse_rebit_consent(token: bytes, verifier: JWSVerifier, ttl: int) -> ConsentIR:
    fiu, outer = verifier.verify(token, "fiu")
    imported = validate_contract(ConsentImport, outer)
    aa, inner = verifier.verify(imported.signed_consent.encode(), "aa")
    consent = validate_contract(RebitConsent, inner)
    if (
        fiu != consent.consumer.id
        or consent.fi_types != ("DEPOSIT",)
        or "TRANSACTIONS" not in consent.types
        or consent.start >= consent.expiry
        or consent.window.start > consent.window.end
        or consent.fetch_type == "ONETIME"
        and consent.frequency.value != 1
    ):
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    if consent.mode != "STORE":
        raise PolicyError(ErrorCode.MODE_UNSUPPORTED)
    if (
        imported.flow == "account-verification"
        and consent.fetch_type != "ONETIME"
        or imported.flow == "repayment-monitoring"
        and consent.fetch_type != "PERIODIC"
    ):
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    tools = compile_tools(consent.purpose.code, imported.flow)
    if not tools:
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    accounts = tuple(
        AccountRef(fip_id=item.fip_id, link_ref=item.link_ref) for item in consent.accounts
    )
    if len(set(accounts)) != len(accounts):
        raise PolicyError(ErrorCode.SCOPE_DENIED)
    return ConsentIR(
        consent_id=imported.consent_id,
        aa_id=aa,
        fiu_id=fiu,
        starts_at=consent.start,
        expires_at=consent.expiry,
        date_window=DateWindow(start=consent.window.start, end=consent.window.end),
        retention_rule=consent.data_life,
        retention_ttl_sec=ttl,
        allowed_account_refs=accounts,
        purpose_code=consent.purpose.code,
        flow=imported.flow,
        mode=consent.mode,
        filters=tuple(item.compile() for item in consent.filters),
        min_salary_paise=imported.min_salary_paise,
        allowed_tools=tools,
        allowed_entity_classes=("CREDIT_AGGREGATES", "BANK_TEMPLATE_MATCHES") if tools else (),
        fetch_type=consent.fetch_type,
        frequency=consent.frequency,
    )


def normalize_rail_time(value: object) -> object:
    if type(value) is int:
        return datetime.fromtimestamp(value / 1000, UTC)
    if isinstance(value, str):
        return parse_timestamp(value)
    return value


def parse_timestamp(value: str) -> datetime:
    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if date.utcoffset() is None:
        raise ValueError("timezone is required")
    return date.astimezone(UTC)


class DepositSchema:
    def __init__(self) -> None:
        resources = files("maryada_mcp.adapters").joinpath("schemas")
        payload = resources.joinpath("deposit_v2.0.0.xsd").read_bytes()
        checksum = resources.joinpath("deposit_v2.0.0.sha256").read_text().strip()
        if hashlib.sha256(payload).hexdigest() != checksum:
            raise ValueError("invalid ReBIT schema checksum")
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        self.schema = etree.XMLSchema(etree.fromstring(payload, parser))

    def parse(
        self, raw: bytes, link_ref: str, window: DateWindow, *, allow_empty: bool = False
    ) -> tuple[DepositRow, ...]:
        if not raw or len(raw) > XML_LIMIT:
            raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
        try:
            depth = 0
            nodes = 0
            root = None
            for event, element in SafeET.iterparse(
                io.BytesIO(raw),
                events=("start", "end"),
                forbid_dtd=True,
                forbid_entities=True,
                forbid_external=True,
            ):
                if event == "start":
                    if depth == 0:
                        root = element
                    depth += 1
                    nodes += 1
                    if (
                        depth > 12
                        or nodes > 20_000
                        or any(len(v) > 4_096 for v in element.attrib.values())
                    ):
                        raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
                else:
                    depth -= 1
            if root is None or root.tag != NS + "Account" or root.get("version") != "2.0.0":
                raise ValueError("unsupported schema")
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            self.schema.assertValid(etree.fromstring(ET.tostring(root), parser))
            if root.get("linkedAccRef") != link_ref:
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            summary = root.find(NS + "Summary")
            if summary is not None and summary.get("currency") != "INR":
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            transactions = root.find(NS + "Transactions")
            if transactions is None:
                if allow_empty:
                    return ()
                raise PolicyError(ErrorCode.NO_STATEMENT)
            declared_start = date.fromisoformat(transactions.attrib["startDate"])
            declared_end = date.fromisoformat(transactions.attrib["endDate"])
            if not (
                declared_start
                <= window.start.astimezone(INDIA_TIME).date()
                <= window.end.astimezone(INDIA_TIME).date()
                <= declared_end
            ):
                raise PolicyError(ErrorCode.DATE_DENIED)
            rows = []
            seen: set[str] = set()
            for item in transactions:
                timestamp = parse_timestamp(item.attrib["transactionTimestamp"])
                if not window.start <= timestamp <= window.end:
                    continue
                identity = item.attrib["txnId"]
                amount = item.attrib["amount"]
                if identity in seen or not MONEY.fullmatch(amount):
                    raise ValueError("invalid transaction")
                seen.add(identity)
                rows.append(
                    DepositRow(
                        timestamp=timestamp,
                        paise=int(Decimal(amount) * 100),
                        credit=item.attrib["type"] == "CREDIT",
                        mode=item.attrib["mode"],
                        narration=item.attrib["narration"],
                        transaction_id=identity,
                    )
                )
            return tuple(rows)
        except (
            ET.ParseError,
            DefusedXmlException,
            etree.LxmlError,
            ValueError,
            KeyError,
            InvalidOperation,
        ) as exc:
            raise PolicyError(ErrorCode.INVALID_XML) from exc

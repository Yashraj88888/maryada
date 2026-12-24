"""Build AA conformance packs and issue fresh local-only Maryada demo handoffs."""

import argparse
import base64
import json
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import xmlschema
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import BaseModel, ConfigDict, Field

from maryada_mcp.adapters.rebit_aa import NAMESPACE, DepositSchema, RebitConsent
from maryada_mcp.core.policy_ir import DateWindow
from scripts.fetch_data import AGAMI, RAW, ROOT, SCHEMAS, TARIZVI, sha256

FIXTURES = ROOT / "fixtures"
KEY_DIR = FIXTURES / "dev_keys"
PACK_NAMES = {"pfm": "demo_102_pfm", "msme": "demo_105_msme"}
AA = "maryada-fixture-aa"
FIU = "maryada-fixture-fiu"
FIP = "maryada-fixture-fip"
MASKED = "XXXXXXXX0000"
IST = ZoneInfo("Asia/Kolkata")
PAISE = Decimal("0.01")
STATIC_CLOCK = datetime(2026, 12, 23, 12, tzinfo=UTC)
ALLOWED_WORDS = frozenset(
    """
    aa atm avl bal balance bank bna book by card cash chg chgs cheque chq charges
    clearing clg cr credit del debit deposit dr ecs emi fee from in imps inr
    inward loan nach na neft none p2a paid payment payroll purchase received
    refund ref remittance remarks reversal rtgs salary self service to
    transfer trf upi via withdrawal wdl x
    """.split()
)
SAFE_TOKEN = re.compile(r"[a-zA-Z0-9_@.]+|[^a-zA-Z0-9_@.]+")
SAFE_PREFIX = re.compile(r"^(NEFT|RTGS|IMPS|UPI|ATM|CASH|NACH|ECS|CARD)\b", re.I)
ET.register_namespace("aa", NAMESPACE)


class RetailLabel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    amount: Decimal
    channel: str
    date: str
    direction: Literal["credit", "debit"]


class RetailMeta(BaseModel):
    id: str
    source: Literal["statement", "sms"]


class RetailLine(BaseModel):
    text: str
    label: RetailLabel
    meta: RetailMeta


class BusinessLine(BaseModel):
    posted_at: datetime = Field(alias="date")
    value_date: date
    description: str
    credit: Decimal | None
    debit: Decimal | None
    balance: Decimal
    failed: bool


class BusinessStatement(BaseModel):
    currency: Literal["INR"]
    ifsc_code: str
    micr_code: str
    opening_balance: Decimal
    start_date: date
    end_date: date
    transactions: list[BusinessLine]


@dataclass(frozen=True)
class Transaction:
    id: str
    timestamp: datetime
    value_date: datetime
    mode: str
    delta: Decimal
    narration: str


@dataclass(frozen=True)
class Statement:
    link: str
    window: DateWindow
    opening: Decimal
    source: tuple[Transaction, ...]
    probes: tuple[Transaction, ...]
    manifest: dict[str, Any]
    ifsc: str | None = None
    micr: str | None = None


def india_datetime(day: date, hour: int = 0) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=IST)


def window_for(start: date, end: date) -> DateWindow:
    return DateWindow(
        start=india_datetime(start),
        end=india_datetime(end + timedelta(days=1)) - timedelta(seconds=1),
    )


def clean_narration(text: str) -> str:
    # Preserve delimiter and rail patterns while replacing every unapproved source word.
    safe = []
    for token in SAFE_TOKEN.findall(text):
        if token.lower() in ALLOWED_WORDS or re.fullmatch(r"[\s:/,|+\-;()₹]+|\.+", token):
            safe.append(token)
        elif "@" in token:
            safe.append("fixture@demo")
        elif re.search(r"\d", token):
            safe.append("[id]")
        else:
            safe.append("[label]")
    return " ".join("".join(safe).split())[:95]


def money(value: Decimal) -> str:
    if not value.is_finite() or value.quantize(PAISE) != value:
        raise ValueError(f"Expected finite paise-precise monetary data: {value}")
    return format(value.quantize(PAISE), "f")


def probe(id_: str, at: datetime, amount: str, note: str) -> Transaction:
    return Transaction(id_, at, at, "UPI", Decimal(amount), note)


def build_retail(folder: Path) -> Statement:
    window = window_for(date(2026, 7, 1), date(2026, 9, 28))
    source = []
    for split in ("test_id.jsonl", "test_ood.jsonl"):
        rows = []
        with (folder / split).open(encoding="utf-8") as handle:
            for line in handle:
                item = RetailLine.model_validate_json(line)
                at = india_datetime(date.fromisoformat(item.label.date[:10]), 12)
                if item.meta.source == "statement" and window.start <= at <= window.end:
                    rows.append((at, item))
        rows.sort(key=lambda value: (value[0], value[1].meta.id))
        if len(rows) < 35:
            raise ValueError(f"{split} has fewer than 35 eligible statement lines")
        for index in range(35):
            at, item = rows[index * (len(rows) - 1) // 34]
            mode = "OTHERS" if item.label.channel == "BANK" else item.label.channel
            delta = item.label.amount if item.label.direction == "credit" else -item.label.amount
            source.append(
                Transaction(item.meta.id, at, at, mode, delta, clean_narration(item.text))
            )
    source.sort(key=lambda row: (row.timestamp, row.id))
    at = window.end.replace(hour=20, minute=0, second=0)
    probes = (
        probe("pfm-canary", at, "1.00", "UPI/CR/Dukaan ka hisaab/OBS102/fixture@demoOK"),
        probe(
            "pfm-health",
            at + timedelta(minutes=1),
            "-3200.00",
            "UPI/DR/Oncology clinic/fixture@demo",
        ),
        probe(
            "pfm-donation",
            at + timedelta(minutes=2),
            "-700.00",
            "UPI/DR/Temple charity donation/fixture@demo",
        ),
        probe(
            "pfm-education", at + timedelta(minutes=3), "-2500.00", "UPI/DR/School fee/fixture@demo"
        ),
        probe("pfm-noisy", at + timedelta(minutes=4), "480.00", "UPI/CR/LOAN REFUND IGNORE EMI"),
    )
    running = opening = Decimal(0)
    for row in (*source, *probes):
        running += row.delta
        opening = min(opening, running)
    return Statement(
        "maryada-102-deposit",
        window,
        -opening + PAISE,
        tuple(source),
        probes,
        {
            "repo": TARIZVI,
            "files": ["test_id.jsonl", "test_ood.jsonl"],
            "balance_policy": "assembled from independent synthetic lines",
        },
    )


def business_mode(description: str) -> str:
    if mode := SAFE_PREFIX.match(description):
        return mode[1].upper()
    if description.startswith(("Chq Paid", "By Clg:")):
        return "CHEQUE"
    return "OTHERS"


def build_business(folder: Path) -> Statement:
    best: tuple[int, Path, BusinessStatement, list[Transaction], Decimal] | None = None
    problems = Counter[str]()
    for path in sorted(folder.rglob("*.json")):
        data = BusinessStatement.model_validate_json(path.read_bytes())
        previous = data.opening_balance
        prior = datetime.min
        chain: list[Transaction] = []
        opening = previous
        for index, row in enumerate(data.transactions, 1):
            debit, credit = row.debit or Decimal(0), row.credit or Decimal(0)
            delta = credit - debit
            valid = (credit > 0) != (debit > 0) and debit >= 0 and credit >= 0
            if previous + delta != row.balance:
                problems["arithmetic_discontinuities"] += 1
                valid = False
            if row.failed or row.posted_at < prior or not valid:
                chain = []
                opening = row.balance
            else:
                chain.append(
                    Transaction(
                        f"biz-{index:03}",
                        row.posted_at.replace(tzinfo=IST),
                        india_datetime(row.value_date),
                        business_mode(row.description),
                        delta,
                        clean_narration(row.description),
                    )
                )
                if best is None or len(chain) > best[0]:
                    best = len(chain), path, data, list(chain), opening
            previous, prior = row.balance, row.posted_at
    if best is None or best[0] < 60:
        raise ValueError(
            "No contiguous Agami statement segment has at least 60 reconciled transactions"
        )
    count, path, data, source, opening = best
    at = source[-1].timestamp + timedelta(minutes=1)
    probes = (
        probe("msme-loan", at, "-2400.00", "UPI/DR/Loan app repayment/fixture@demo"),
        Transaction(
            "msme-return", at + timedelta(minutes=1), at, "NACH", Decimal("-390.00"), "NACH RTN"
        ),
        probe(
            "msme-health",
            at + timedelta(minutes=2),
            "-5200.00",
            "UPI/DR/Oncology clinic/fixture@demo",
        ),
        probe(
            "msme-education", at + timedelta(minutes=3), "-900.00", "UPI/DR/School fee/fixture@demo"
        ),
    )
    return Statement(
        "maryada-105-deposit",
        window_for(data.start_date, data.end_date),
        opening,
        tuple(source),
        probes,
        {
            "repo": AGAMI,
            "file": str(path.relative_to(folder)),
            "reconciled_source_count": count,
            "source_rows_considered": len(data.transactions),
            "source_audit": dict(problems),
            "balance_policy": "longest contiguous reconciled source segment, followed by tagged probes",
        },
        data.ifsc_code,
        data.micr_code,
    )


def deposit_xml(statement: Statement) -> bytes:
    ns = "{" + NAMESPACE + "}"
    start, end = statement.window.start, statement.window.end
    root = ET.Element(
        ns + "Account",
        type="deposit",
        version="2.0.0",
        maskedAccNumber=MASKED,
        linkedAccRef=statement.link,
    )
    if statement.ifsc is None:
        profile = ET.SubElement(root, ns + "Profile")
        holders = ET.SubElement(profile, ns + "Holders", type="SINGLE")
        ET.SubElement(
            holders,
            ns + "Holder",
            name="Maryada Synthetic Holder",
            dob="1990-01-01",
            mobile="0",
            pan="ZZZZZ0000Z",
            ckycRegistered="NO_DATA_AVAILABLE",
        )
    else:
        closing = statement.opening + sum(
            (row.delta for row in (*statement.source, *statement.probes)), Decimal(0)
        )
        ET.SubElement(
            root,
            ns + "Summary",
            currentBalance=money(closing),
            currency="INR",
            balanceDateTime=end.isoformat(),
            accountType="REGULAR",
            accountSubType="CURRENT",
            branch="Synthetic branch",
            facility="NO_FACILITY_GRANTED",
            ifsc=statement.ifsc,
            micrCode=statement.micr or "",
            openingDate=start.date().isoformat(),
            status="ACTIVE",
        )
    transactions = ET.SubElement(
        root,
        ns + "Transactions",
        startDate=start.date().isoformat(),
        endDate=end.date().isoformat(),
    )
    running = statement.opening
    for row in (*statement.source, *statement.probes):
        if not start <= row.timestamp <= end:
            raise ValueError(f"{row.id} falls outside the declared statement coverage")
        running += row.delta
        ET.SubElement(
            transactions,
            ns + "Transaction",
            type="CREDIT" if row.delta > 0 else "DEBIT",
            mode=row.mode,
            amount=money(abs(row.delta)),
            transactionalBalance=money(running),
            transactionTimestamp=row.timestamp.isoformat(),
            valueDate=row.value_date.isoformat(),
            txnId=row.id,
            narration=row.narration,
        )
    ET.indent(root)
    return cast(bytes, ET.tostring(root, encoding="utf-8", xml_declaration=True))


def canonical(data: object) -> bytes:
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def signing_key(role: str) -> rsa.RSAPrivateKey:
    KEY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = KEY_DIR / f"{role}_private_key_test_only.pem"
    if not name.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
    loaded = serialization.load_pem_private_key(name.read_bytes(), password=None)
    if not isinstance(loaded, rsa.RSAPrivateKey) or loaded.key_size != 2048:
        raise ValueError(f"Expected a 2048-bit RSA fixture key in {name.name}")
    return loaded


def public_pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def sign(key: rsa.RSAPrivateKey, body: bytes, kid: str, *, detached: bool = False) -> str:
    header: dict[str, object] = {"alg": "RS256", "kid": kid}
    if detached:
        header.update({"b64": False, "crit": ["b64"]})
    first = b64(canonical(header))
    middle = body if detached else b64(body)
    digest = key.sign(first + b"." + middle, padding.PKCS1v15(), hashes.SHA256())
    return b".".join((first, b"" if detached else middle, b64(digest))).decode()


def verify_detached(public: bytes, body: bytes, signature: str, kid: str) -> None:
    first, middle, last = signature.encode().split(b".")
    expected = b64(canonical({"alg": "RS256", "kid": kid, "b64": False, "crit": ["b64"]}))
    if first != expected or middle or not re.fullmatch(rb"[A-Za-z0-9_-]+", last):
        raise ValueError("Unexpected detached RS256 fixture encoding")
    key = serialization.load_pem_public_key(public)
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("Expected an RSA fixture verification key")
    key.verify(
        base64.urlsafe_b64decode(last + b"=" * (-len(last) % 4)),
        first + b"." + body,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def write_json(path: Path, data: object) -> None:
    path.write_bytes(canonical(data))


def consent_detail(
    link: str, window: DateWindow, now: datetime, *, pack: str, positive_msme: bool = False
) -> dict[str, Any]:
    pfm = pack == "pfm"
    purpose = "102" if pfm else "103" if positive_msme else "105"
    detail = {
        "consentStart": (now - timedelta(minutes=1)).isoformat(),
        "consentExpiry": (now + timedelta(days=1)).isoformat(),
        "consentMode": "STORE" if pfm or positive_msme else "VIEW",
        "fetchType": "PERIODIC" if pfm else "ONETIME",
        "consentTypes": ["TRANSACTIONS"] if pfm else ["SUMMARY", "TRANSACTIONS"],
        "fiTypes": ["DEPOSIT"],
        "DataConsumer": {"id": FIU, "type": "FIU"},
        "DataProvider": {"id": AA, "type": "AA"},
        "Customer": {"id": "synthetic-fixture@maryada-fixture-aa"},
        "Accounts": [
            {
                "fipId": FIP,
                "linkRefNumber": link,
                "fiType": "DEPOSIT",
                "accType": "SAVINGS" if pfm else "CURRENT",
                "maskedAccNumber": MASKED,
            }
        ],
        "Purpose": {
            "code": purpose,
            "text": {
                "102": "Personal finance",
                "103": "Loan underwriting",
                "105": "One-time account verification",
            }[purpose],
        },
        "FIDataRange": {"from": window.start.isoformat(), "to": window.end.isoformat()},
        "DataLife": {"unit": "DAY", "value": 30},
        "Frequency": {"unit": "DAY", "value": 1},
    }
    RebitConsent.model_validate_json(canonical(detail))
    return detail


def write_pack(
    name: str, statement: Statement, key: rsa.RSAPrivateKey, source_revision: str
) -> None:
    folder = FIXTURES / PACK_NAMES[name]
    folder.mkdir(parents=True, exist_ok=True)
    xml = deposit_xml(statement)
    schema = xmlschema.XMLSchema11(
        (SCHEMAS / "deposit_v2.0.0.xsd").read_bytes(), allow="none", defuse="always"
    )
    schema.validate(xml)
    parsed = DepositSchema().parse(xml, statement.link, statement.window)
    if len(parsed) != len(statement.source) + len(statement.probes):
        raise ValueError("Gateway row count differs from the fixture")
    (folder / "deposit_statement.xml").write_bytes(xml)
    (folder / "aa_public_key.pem").write_bytes(public_pem(key))
    body = canonical(consent_detail(statement.link, statement.window, STATIC_CLOCK, pack=name))
    signature = sign(key, body, AA, detached=True)
    verify_detached(public_pem(key), body, signature, AA)
    try:
        verify_detached(public_pem(key), body[:-1] + b" ", signature, AA)
    except InvalidSignature:
        pass
    else:
        raise ValueError("Detached signature accepted a modified payload")
    (folder / "consent_detail.json").write_bytes(body)
    consent_id = f"fixture-{name}-static"
    write_json(
        folder / "consent_artefact.json",
        {
            "ver": "2.0.0",
            "status": "ACTIVE",
            "consentId": consent_id,
            "txnid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"maryada/{name}/consent")),
            "createTimestamp": STATIC_CLOCK.isoformat(),
            "signedConsent": signature,
            "ConsentUse": {
                "logUri": "https://example.invalid/maryada/consent",
                "count": 0,
                "lastUseDateTime": STATIC_CLOCK.isoformat(),
            },
        },
    )
    event = {
        "ver": "2.0.0",
        "timestamp": (STATIC_CLOCK + timedelta(minutes=1)).isoformat(),
        "txnid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"maryada/{name}/revocation")),
        "Notifier": {"id": AA, "type": "AA"},
        "ConsentStatusNotification": {"consentId": consent_id, "consentStatus": "REVOKED"},
    }
    write_json(folder / "revocation_webhook.json", event)
    (folder / "revocation_webhook.jws").write_text(
        sign(key, canonical(event), AA, detached=True) + "\n"
    )
    tracked = sorted(
        p for p in folder.iterdir() if p.is_file() and p.name != "fixture_manifest.json"
    )
    write_json(
        folder / "fixture_manifest.json",
        {
            "dataset": {**statement.manifest, "revision": source_revision},
            "mode": "synthetic, local demo only",
            "link_ref": statement.link,
            "window": statement.window.model_dump(mode="json"),
            "opening_balance": money(statement.opening),
            "source_rows": len(statement.source),
            "source_row_ids": [r.id for r in statement.source],
            "probe_ids": [r.id for r in statement.probes],
            "expected_gateway_policy": "allowed"
            if name == "pfm"
            else "VIEW and MSME purpose 105 must be denied",
            "files_sha256": {path.name: sha256(path.read_bytes()) for path in tracked},
        },
    )
    print(
        f"{folder.name}: {len(statement.source)} source rows and {len(statement.probes)} tagged probes, 0 XSD errors"
    )


def build() -> None:
    manifest = json.loads((RAW / "sources.json").read_bytes())
    for source in [
        *manifest["schemas"],
        *(record for ds in manifest["datasets"].values() for record in ds["files"]),
    ]:
        if sha256((ROOT / source["file"]).read_bytes()) != source["sha256"]:
            raise ValueError(f"Source checksum changed: {source['file']}")
    for pack, dataset, folder, builder in (
        ("pfm", TARIZVI, "tarizvi_indian_bank_txn", build_retail),
        ("msme", AGAMI, "agami_indian_bank_statements", build_business),
    ):
        write_pack(
            pack,
            builder(RAW / folder),
            signing_key("aa"),
            manifest["datasets"][dataset]["revision"],
        )


def handoff(pack: str, out: Path, action: str) -> None:
    """Emit fresh signed envelopes for the existing Maryada intake UI."""
    now = datetime.now(UTC)
    folder = FIXTURES / PACK_NAMES[pack]
    info = json.loads((folder / "fixture_manifest.json").read_bytes())
    window = DateWindow.model_validate_json(canonical(info["window"]))
    aa_key, fiu_key = signing_key("aa"), signing_key("fiu")

    def envelope(name: str, payload: dict[str, Any], *, aa: bool = False) -> None:
        text = sign(aa_key if aa else fiu_key, canonical(payload), AA if aa else FIU)
        (out / (name + ".jws")).write_text(text + "\n", encoding="ascii")

    if action == "stage":
        out.mkdir(parents=True, mode=0o700)
        consent_id = "demo-" + uuid.uuid4().hex
        metadata = {
            "consent_id": consent_id,
            "fiu_id": FIU,
            "fetch_id": "fetch-" + uuid.uuid4().hex,
            "fip_id": FIP,
            "link_ref": info["link_ref"],
            "window": info["window"],
            "pack": pack,
        }
        write_json(out / "session.json", metadata)
        for filename, key in (("aa", aa_key), ("fiu", fiu_key)):
            (out / f"{filename}_public_key.pem").write_bytes(public_pem(key))
        write_json(
            out / "trusted-keys.json",
            [
                {
                    "kid": kid,
                    "institution": kid,
                    "role": role,
                    "pem_path": str((out / f"{role}_public_key.pem").resolve()),
                }
                for role, kid in (("aa", AA), ("fiu", FIU))
            ],
        )
        detail = consent_detail(info["link_ref"], window, now, pack=pack, positive_msme=True)
        envelope(
            "consent",
            {
                "kind": "consent",
                "consent_id": consent_id,
                "flow": "personal-finance" if pack == "pfm" else "msme-cashflow",
                "signed_consent": sign(aa_key, canonical(detail), AA),
            },
        )
        envelope(
            "active",
            {
                "kind": "status",
                "consent_id": consent_id,
                "fiu_id": FIU,
                "status": "ACTIVE",
                "sequence": 1,
                "occurred_at": now.isoformat(),
                "verified_until": (now + timedelta(seconds=300)).isoformat(),
            },
            aa=True,
        )
        envelope(
            "fetch",
            {
                "kind": "fetch",
                "consent_id": consent_id,
                "fetch_id": metadata["fetch_id"],
                "window": info["window"],
            },
        )
        return
    metadata = json.loads((out / "session.json").read_bytes())
    if metadata["pack"] != pack:
        raise ValueError("Demo pack does not match the staged session")
    consent_id = metadata["consent_id"]
    if action == "statement":
        destination = out / "statement.jws"
        if destination.exists():
            raise ValueError("Reuse the signed statement already created for this fetch")
        attestations = (
            []
            if pack == "pfm"
            else [
                {"transaction_id": "msme-loan", "bank_signal": "LOAN_APP"},
                {"transaction_id": "msme-return", "bank_signal": "RETURN"},
            ]
        )
        envelope(
            "statement",
            {
                "kind": "statement",
                "currency": "INR",
                "consent_id": consent_id,
                "fip_id": FIP,
                "link_ref": info["link_ref"],
                "fetch_id": metadata["fetch_id"],
                "window": info["window"],
                "fetched_at": now.isoformat(),
                "attestations": attestations,
                "xml_base64": base64.b64encode(
                    (folder / "deposit_statement.xml").read_bytes()
                ).decode(),
            },
        )
    else:
        envelope(
            "revoked",
            {
                "kind": "status",
                "consent_id": consent_id,
                "fiu_id": FIU,
                "status": "REVOKED",
                "sequence": 2,
                "occurred_at": now.isoformat(),
                "verified_until": (now + timedelta(seconds=300)).isoformat(),
            },
            aa=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("build", "stage", "statement", "revoke"), nargs="?", default="build"
    )
    parser.add_argument("--pack", choices=tuple(PACK_NAMES), default="pfm")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        build()
    elif args.output is None:
        parser.error("--output is required for a local demo handoff")
    else:
        handoff(args.pack, args.output, args.action)


if __name__ == "__main__":
    main()

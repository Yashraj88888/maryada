import hashlib
import hmac
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import AwareDatetime, ValidationError

from maryada_mcp.core.action_plan import (
    ActionPlan,
    ApprovalChallenge,
    ApprovalRequired,
    EvidenceBucket,
    EvidenceSummary,
    IncomeMonth,
    IncomeSummary,
)
from maryada_mcp.core.compiler import (
    INDIA_TIME,
    cache_deadline,
    clip_window,
    fetch_period_start,
    require_current,
)
from maryada_mcp.core.fast_path_parser import Category, ClassifiedRow
from maryada_mcp.core.policy_ir import (
    TOOL_NAME,
    AccountRef,
    ConsentIR,
    Contract,
    DateWindow,
    ErrorCode,
    PolicyError,
    RevocationState,
    SessionBinding,
    ToolName,
    iso_utc,
)
from maryada_mcp.core.receipt_ledger import GENESIS, ProcessingReceipt, ReceiptDraft, verify_chain
from maryada_mcp.core.revocation_store import (
    ConsentSnapshot,
    next_snapshot,
    require_active,
)

from .rebit_aa import FETCH_GRANT_TTL_SECONDS, FetchRequest, StatementImport
from .sqlite_ledger import append_receipt, initialize_ledger

DELIVERY_LEASE_SECONDS = 20


class StoredStatement(Contract):
    consent_key: str
    account_key: str
    window: DateWindow
    fetched_at: AwareDatetime
    expires_at: AwareDatetime
    rows: tuple[ClassifiedRow, ...]
    projection_version: int = 1


SCHEMA = """
CREATE TABLE IF NOT EXISTS consents (
    id TEXT PRIMARY KEY, payload BLOB NOT NULL, status BLOB,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fetches (
    consent TEXT NOT NULL, id TEXT NOT NULL, occurred_at TEXT NOT NULL,
    PRIMARY KEY (consent, id)
);
CREATE TABLE IF NOT EXISTS fetch_grants (
    consent TEXT NOT NULL, id TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (consent, id)
);
CREATE TABLE IF NOT EXISTS gateway_control (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), suspended INTEGER NOT NULL
);
INSERT OR IGNORE INTO gateway_control VALUES (1,0);
CREATE TABLE IF NOT EXISTS deliveries (
    consent TEXT NOT NULL, fetch_id TEXT NOT NULL, account TEXT NOT NULL,
    digest TEXT NOT NULL, complete INTEGER NOT NULL DEFAULT 0, lease_until TEXT,
    PRIMARY KEY (consent, fetch_id, account)
);
CREATE TABLE IF NOT EXISTS statements (
    consent TEXT NOT NULL, account TEXT NOT NULL,
    start_at TEXT NOT NULL, end_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    occurred_at TEXT NOT NULL, payload BLOB NOT NULL,
    PRIMARY KEY (consent, account)
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, consent TEXT NOT NULL, action TEXT NOT NULL,
    expires_at TEXT NOT NULL, payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS approvals_action ON approvals(action);
CREATE INDEX IF NOT EXISTS statement_expiry ON statements(expires_at);
CREATE INDEX IF NOT EXISTS consent_expiry ON consents(expires_at);
"""


class SQLiteState:
    def __init__(self, path: Path, encryption_key: bytes, receipt_key: bytes) -> None:
        self.path = path
        self.box = Fernet(encryption_key)
        self.key = receipt_key
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        try:
            with self.transaction(write=False) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
                initialize_ledger(db)
            with self.transaction() as db:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(deliveries)")}
                if "lease_until" not in columns:
                    db.execute("ALTER TABLE deliveries ADD COLUMN lease_until TEXT")
        except sqlite3.Error as exc:
            raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE) from exc

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        try:
            db = sqlite3.connect(self.path, isolation_level=None, timeout=4)
        except sqlite3.Error as exc:
            raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE) from exc
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except (sqlite3.Error, InvalidToken, ValidationError) as exc:
            db.rollback()
            raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE) from exc
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def ref(self, namespace: str, *values: str) -> str:
        message = "\x00".join((namespace, *values)).encode()
        return hmac.digest(self.key, message, hashlib.sha256).hex()

    def consent_key(self, consent_id: str) -> str:
        return self.ref("consent", consent_id)

    def account_key(self, account: AccountRef) -> str:
        return self.ref("account", account.fip_id, account.link_ref)

    def read_consent(
        self, db: sqlite3.Connection, key: str
    ) -> tuple[ConsentIR, ConsentSnapshot | None]:
        current = db.execute("SELECT payload,status FROM consents WHERE id=?", (key,)).fetchone()
        if current is None:
            raise PolicyError(ErrorCode.CONSENT_UNAVAILABLE)
        consent = ConsentIR.model_validate_json(self.box.decrypt(current["payload"]))
        status = current["status"]
        snapshot = ConsentSnapshot.model_validate_json(self.box.decrypt(status)) if status else None
        if self.consent_key(consent.consent_id) != key or (
            snapshot is not None and snapshot.consent_id != consent.consent_id
        ):
            raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE)
        return consent, snapshot

    def record(self, draft: ReceiptDraft) -> ProcessingReceipt:
        with self.transaction() as db:
            return append_receipt(db, draft, self.key)

    def import_consent(self, consent: ConsentIR, now: datetime) -> bool:
        require_current(consent, now)
        key = self.consent_key(consent.consent_id)
        with self.transaction() as db:
            row = db.execute("SELECT payload FROM consents WHERE id=?", (key,)).fetchone()
            if row is not None:
                existing = ConsentIR.model_validate_json(self.box.decrypt(row["payload"]))
                if existing == consent:
                    return False
                raise PolicyError(ErrorCode.CONFLICT)
            db.execute(
                "INSERT INTO consents(id,payload,expires_at) VALUES (?,?,?)",
                (
                    key,
                    self.box.encrypt(consent.model_dump_json().encode()),
                    iso_utc(consent.expires_at),
                ),
            )
            append_receipt(
                db,
                ReceiptDraft(timestamp=now, operation="consent", outcome="allow", consent_ref=key),
                self.key,
            )
        return True

    def apply_status(self, snapshot: ConsentSnapshot, aa: str, fiu: str, now: datetime) -> bool:
        key = self.consent_key(snapshot.consent_id)
        with self.transaction() as db:
            consent, current = self.read_consent(db, key)
            if (consent.aa_id, consent.fiu_id) != (aa, fiu):
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            new = next_snapshot(current, snapshot)
            if new == current:
                return False
            db.execute(
                "UPDATE consents SET status=? WHERE id=?",
                (self.box.encrypt(new.model_dump_json().encode()), key),
            )
            if new.status is not RevocationState.ACTIVE:
                db.execute("DELETE FROM statements WHERE consent=?", (key,))
                db.execute("DELETE FROM approvals WHERE consent=?", (key,))
                db.execute("DELETE FROM fetch_grants WHERE consent=?", (key,))
            append_receipt(
                db,
                ReceiptDraft(
                    timestamp=now,
                    operation="status",
                    outcome="allow",
                    consent_ref=key,
                    consent_revision=new.sequence,
                ),
                self.key,
            )
        return True

    @staticmethod
    def require_enabled(db: sqlite3.Connection) -> None:
        state = db.execute("SELECT suspended FROM gateway_control WHERE singleton=1").fetchone()
        if state is None or state[0]:
            raise PolicyError(ErrorCode.GATEWAY_SUSPENDED)

    def set_suspension(self, suspended: bool) -> None:
        with self.transaction() as db:
            current = db.execute(
                "SELECT suspended FROM gateway_control WHERE singleton=1"
            ).fetchone()
            if current is None:
                raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE)
            if bool(current[0]) == suspended:
                return
            db.execute("UPDATE gateway_control SET suspended=? WHERE singleton=1", (suspended,))
            if suspended:
                db.execute("DELETE FROM approvals")
                db.execute("DELETE FROM fetch_grants")
                db.execute("DELETE FROM deliveries WHERE complete=0")
            append_receipt(
                db,
                ReceiptDraft(
                    timestamp=datetime.now(UTC),
                    operation="suspension",
                    outcome="deny" if suspended else "allow",
                    reason=ErrorCode.GATEWAY_SUSPENDED if suspended else None,
                ),
                self.key,
            )

    def grant_fetch(self, request: FetchRequest, identity: str, max_fetches: int) -> bool:
        with self.transaction() as db:
            now = datetime.now(UTC)
            self.require_enabled(db)
            key = self.consent_key(request.consent_id)
            consent, status = self.read_consent(db, key)
            require_current(consent, now)
            snapshot = require_active(status, now)
            if identity != consent.fiu_id or not consent.allowed_tools:
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            if clip_window(consent.date_window, request.window) != request.window:
                raise PolicyError(ErrorCode.DATE_DENIED)
            fetch = self.ref("fetch", request.fetch_id)
            start, end = iso_utc(request.window.start), iso_utc(request.window.end)
            grant = db.execute(
                "SELECT start_at,end_at,expires_at FROM fetch_grants WHERE consent=? AND id=?",
                (key, fetch),
            ).fetchone()
            if grant is not None:
                if (grant["start_at"], grant["end_at"]) != (start, end) or grant[
                    "expires_at"
                ] <= iso_utc(now):
                    raise PolicyError(ErrorCode.CONFLICT)
                return False
            if db.execute(
                "SELECT 1 FROM fetches WHERE consent=? AND id=?", (key, fetch)
            ).fetchone():
                raise PolicyError(ErrorCode.CONFLICT)
            period = iso_utc(fetch_period_start(consent, now))
            count = db.execute(
                "SELECT COUNT(*) FROM fetches WHERE consent=? AND occurred_at>=?", (key, period)
            ).fetchone()[0]
            limit = (
                1 if consent.fetch_type == "ONETIME" else min(max_fetches, consent.frequency.value)
            )
            if count >= limit:
                raise PolicyError(ErrorCode.FETCH_LIMIT)
            expires = min(
                now + timedelta(seconds=FETCH_GRANT_TTL_SECONDS),
                consent.expires_at,
                snapshot.verified_until,
            )
            db.execute("INSERT INTO fetches VALUES (?, ?, ?)", (key, fetch, iso_utc(now)))
            db.execute(
                "INSERT INTO fetch_grants VALUES (?, ?, ?, ?, ?)",
                (key, fetch, start, end, iso_utc(expires)),
            )
            append_receipt(
                db,
                ReceiptDraft(
                    timestamp=now,
                    operation="fetch",
                    outcome="allow",
                    consent_ref=key,
                    consent_revision=snapshot.sequence,
                ),
                self.key,
            )
            return True

    def authorize_statement(
        self,
        db: sqlite3.Connection,
        ingest: StatementImport,
        identity: str,
        now: datetime,
    ) -> tuple[ConsentIR, ConsentSnapshot, str, str]:
        self.require_enabled(db)
        key = self.consent_key(ingest.consent_id)
        consent, state = self.read_consent(db, key)
        require_current(consent, now)
        snapshot = require_active(state, now)
        account = AccountRef(fip_id=ingest.fip_id, link_ref=ingest.link_ref)
        if (
            identity != consent.fiu_id
            or account not in consent.allowed_account_refs
            or not consent.allowed_tools
            or not consent.starts_at <= ingest.fetched_at <= now
            or now >= cache_deadline(consent, ingest.fetched_at)
        ):
            raise PolicyError(ErrorCode.SCOPE_DENIED)
        if clip_window(consent.date_window, ingest.window) != ingest.window:
            raise PolicyError(ErrorCode.DATE_DENIED)
        return consent, snapshot, key, self.account_key(account)

    def reserve(
        self,
        ingest: StatementImport,
        identity: str,
        digest: str,
    ) -> tuple[ConsentIR, int, str | None]:
        with self.transaction() as db:
            now = datetime.now(UTC)
            now_iso = iso_utc(now)
            consent, snapshot, key, account = self.authorize_statement(db, ingest, identity, now)
            fetch = self.ref("fetch", ingest.fetch_id)
            existing = db.execute(
                "SELECT digest,complete,lease_until FROM deliveries WHERE consent=? AND fetch_id=? AND account=?",
                (key, fetch, account),
            ).fetchone()
            if existing is not None:
                if existing["digest"] != digest:
                    raise PolicyError(ErrorCode.CONFLICT)
                if existing["complete"]:
                    return consent, snapshot.sequence, None
                if existing["lease_until"] and existing["lease_until"] > now_iso:
                    raise PolicyError(ErrorCode.CONFLICT)
            fetched_at = iso_utc(ingest.fetched_at)
            grant = db.execute(
                """SELECT g.start_at,g.end_at,g.expires_at,f.occurred_at
                   FROM fetch_grants g JOIN fetches f USING(consent,id)
                   WHERE g.consent=? AND g.id=?""",
                (key, fetch),
            ).fetchone()
            if (
                grant is None
                or not grant["occurred_at"] <= fetched_at < grant["expires_at"]
                or grant["expires_at"] <= now_iso
            ):
                raise PolicyError(ErrorCode.FETCH_AUTHORIZATION_REQUIRED)
            if (
                not grant["start_at"]
                <= iso_utc(ingest.window.start)
                <= iso_utc(ingest.window.end)
                <= grant["end_at"]
            ):
                raise PolicyError(ErrorCode.DATE_DENIED)
            lease = min(
                iso_utc(now + timedelta(seconds=DELIVERY_LEASE_SECONDS)), grant["expires_at"]
            )
            db.execute(
                """INSERT INTO deliveries(consent,fetch_id,account,digest,lease_until)
                   VALUES (?,?,?,?,?) ON CONFLICT(consent,fetch_id,account)
                   DO UPDATE SET lease_until=excluded.lease_until""",
                (key, fetch, account, digest, lease),
            )
            return consent, snapshot.sequence, lease

    def require_delivery(
        self,
        db: sqlite3.Connection,
        key: str,
        account: str,
        fetch_id: str,
        lease: str,
        now: datetime,
    ) -> None:
        delivery = db.execute(
            "SELECT complete,lease_until FROM deliveries WHERE consent=? AND fetch_id=? AND account=?",
            (key, self.ref("fetch", fetch_id), account),
        ).fetchone()
        if delivery is None or delivery["complete"]:
            raise PolicyError(ErrorCode.FETCH_AUTHORIZATION_REQUIRED)
        if delivery["lease_until"] != lease or lease <= iso_utc(now):
            raise PolicyError(ErrorCode.CONFLICT)

    def commit_statement(
        self,
        ingest: StatementImport,
        identity: str,
        revision: int,
        lease: str,
        rows: tuple[ClassifiedRow, ...],
        duration_ms: int,
        findings: tuple[ErrorCode, ...] = (),
    ) -> None:
        with self.transaction() as db:
            now = datetime.now(UTC)
            consent, snapshot, key, account = self.authorize_statement(db, ingest, identity, now)
            self.require_delivery(db, key, account, ingest.fetch_id, lease, now)
            if revision != snapshot.sequence:
                raise PolicyError(ErrorCode.STALE_STATUS)
            latest = db.execute(
                "SELECT occurred_at FROM statements WHERE consent=? AND account=?", (key, account)
            ).fetchone()
            occurred_at = iso_utc(ingest.fetched_at)
            if latest is not None and latest["occurred_at"] >= occurred_at:
                raise PolicyError(ErrorCode.CONFLICT)
            expiry = cache_deadline(consent, ingest.fetched_at)
            statement = StoredStatement(
                consent_key=key,
                account_key=account,
                window=ingest.window,
                fetched_at=ingest.fetched_at,
                expires_at=expiry,
                rows=rows,
                projection_version=2,
            )
            db.execute(
                """INSERT INTO statements VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(consent,account) DO UPDATE SET
                  start_at=excluded.start_at, end_at=excluded.end_at, expires_at=excluded.expires_at,
                  occurred_at=excluded.occurred_at, payload=excluded.payload""",
                (
                    key,
                    account,
                    iso_utc(ingest.window.start),
                    iso_utc(ingest.window.end),
                    iso_utc(expiry),
                    occurred_at,
                    self.box.encrypt(statement.model_dump_json().encode()),
                ),
            )
            db.execute(
                "UPDATE deliveries SET complete=1,lease_until=NULL WHERE consent=? AND fetch_id=? AND account=?",
                (key, self.ref("fetch", ingest.fetch_id), account),
            )
            append_receipt(
                db,
                ReceiptDraft(
                    timestamp=now,
                    operation="statement",
                    outcome="allow",
                    duration_ms=duration_ms,
                    consent_ref=key,
                    consent_revision=revision,
                ),
                self.key,
            )
            for finding in findings:
                append_receipt(
                    db,
                    ReceiptDraft(
                        timestamp=now,
                        operation="quarantine",
                        outcome="deny",
                        reason=finding,
                        consent_ref=key,
                        consent_revision=revision,
                    ),
                    self.key,
                )

    def session_policy(self, consent_id: str, fiu: str) -> ConsentIR:
        with self.transaction(write=False) as db:
            self.require_enabled(db)
            consent, status = self.read_consent(db, self.consent_key(consent_id))
            now = datetime.now(UTC)
            require_current(consent, now)
            require_active(status, now)
            if consent.fiu_id != fiu or not consent.allowed_tools:
                raise PolicyError(ErrorCode.SCOPE_DENIED)
            return consent

    def authenticate_scope(
        self,
        db: sqlite3.Connection,
        session: SessionBinding,
        now: datetime,
        tool: ToolName,
    ) -> tuple[ConsentIR, ConsentSnapshot]:
        self.require_enabled(db)
        if now >= session.expires_at:
            raise PolicyError(ErrorCode.UNAUTHENTICATED)
        consent, status = self.read_consent(db, self.consent_key(session.consent_id))
        require_current(consent, now)
        if (
            consent.fiu_id != session.fiu_id
            or tool not in session.tools
            or tool not in consent.allowed_tools
        ):
            raise PolicyError(ErrorCode.SCOPE_DENIED)
        return consent, require_active(status, now)

    def approvals(self, now: datetime) -> list[dict[str, str | int]]:
        with self.transaction(write=False) as db:
            rows = db.execute(
                "SELECT payload FROM approvals WHERE expires_at>? ORDER BY expires_at LIMIT 100",
                (iso_utc(now),),
            ).fetchall()
            pending = [
                ApprovalChallenge.model_validate_json(self.box.decrypt(row[0])) for row in rows
            ]
            return [item.public_view() for item in pending if item.state == "pending"]

    def decide(self, identifier: str, approved: bool, now: datetime) -> None:
        with self.transaction() as db:
            row = db.execute(
                "SELECT consent,payload FROM approvals WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                raise PolicyError(ErrorCode.APPROVAL_DENIED)
            challenge = ApprovalChallenge.model_validate_json(self.box.decrypt(row["payload"]))
            self.require_enabled(db)
            consent, status = self.read_consent(db, row["consent"])
            require_current(consent, now)
            current = require_active(status, now)
            if (
                challenge.id != identifier
                or challenge.plan.consent_id != consent.consent_id
                or challenge.state != "pending"
                or now >= challenge.expires_at
                or current.sequence != challenge.plan.consent_revision
            ):
                raise PolicyError(ErrorCode.APPROVAL_DENIED)
            new = challenge.model_copy(update={"state": "approved" if approved else "denied"})
            db.execute(
                "UPDATE approvals SET payload=? WHERE id=?",
                (self.box.encrypt(new.model_dump_json().encode()), identifier),
            )
            append_receipt(
                db,
                ReceiptDraft(
                    timestamp=now,
                    operation="approval",
                    outcome="allow" if approved else "deny",
                    consent_ref=row["consent"],
                    consent_revision=current.sequence,
                ),
                self.key,
            )

    def read_report(
        self,
        session: SessionBinding,
        requested: DateWindow,
        tool: ToolName = TOOL_NAME,
        *,
        prepare_only: bool = False,
        confirmed_id: str | None = None,
    ) -> IncomeSummary | EvidenceSummary | ApprovalRequired | ApprovalChallenge:
        operation: Literal["income", "report"] = "income" if tool == TOOL_NAME else "report"
        with self.transaction() as db:
            now = datetime.now(UTC)
            consent, snapshot = self.authenticate_scope(db, session, now, tool)
            window = clip_window(consent.date_window, requested)
            key = self.consent_key(consent.consent_id)
            data = db.execute(
                """SELECT account,payload,expires_at,occurred_at FROM statements
                WHERE consent=? AND start_at<=? AND end_at>=? AND expires_at>?""",
                (key, iso_utc(window.start), iso_utc(window.end), iso_utc(now)),
            ).fetchall()
            if {item["account"] for item in data} != {
                self.account_key(item) for item in consent.allowed_account_refs
            }:
                raise PolicyError(ErrorCode.NO_STATEMENT)
            action = self.ref(
                "action",
                session.session_id,
                tool,
                key,
                str(snapshot.sequence),
                iso_utc(window.start),
                iso_utc(window.end),
                *(
                    item["account"] + ":" + item["occurred_at"]
                    for item in sorted(data, key=lambda row: row["account"])
                ),
            )
            plan = ActionPlan(
                session_id=session.session_id,
                consent_id=consent.consent_id,
                window=window,
                purpose=consent.flow,
                tool=tool,
                consent_revision=snapshot.sequence,
                dataset_digest=action,
            )
            pending = db.execute(
                "SELECT payload FROM approvals WHERE action=? AND expires_at>? ORDER BY expires_at DESC LIMIT 1",
                (action, iso_utc(now)),
            ).fetchone()
            if pending is None:
                if confirmed_id is not None:
                    raise PolicyError(ErrorCode.APPROVAL_DENIED)
                active = db.execute(
                    "SELECT COUNT(*) FROM approvals WHERE expires_at>?", (iso_utc(now),)
                ).fetchone()[0]
                if active >= 100:
                    raise PolicyError(ErrorCode.LIMIT_EXCEEDED)
                expires = min(
                    now + timedelta(minutes=3),
                    consent.expires_at,
                    session.expires_at,
                    snapshot.verified_until,
                )
                challenge = ApprovalChallenge(
                    id=secrets.token_urlsafe(24), state="pending", plan=plan, expires_at=expires
                )
                db.execute(
                    "INSERT INTO approvals VALUES (?, ?, ?, ?, ?)",
                    (
                        challenge.id,
                        key,
                        action,
                        iso_utc(expires),
                        self.box.encrypt(challenge.model_dump_json().encode()),
                    ),
                )
                append_receipt(
                    db,
                    ReceiptDraft(
                        timestamp=now,
                        operation=operation,
                        outcome="pending",
                        consent_ref=key,
                        consent_revision=snapshot.sequence,
                    ),
                    self.key,
                )
                return challenge if prepare_only else ApprovalRequired()
            challenge = ApprovalChallenge.model_validate_json(self.box.decrypt(pending["payload"]))
            if challenge.plan != plan:
                raise PolicyError(ErrorCode.APPROVAL_DENIED)
            if prepare_only:
                if challenge.state not in {"pending", "approved"}:
                    raise PolicyError(ErrorCode.APPROVAL_DENIED)
                return challenge
            if confirmed_id is not None and (
                not session.native_approval
                or tool != "get_cashflow_evidence"
                or confirmed_id != challenge.id
            ):
                raise PolicyError(ErrorCode.APPROVAL_DENIED)
            if challenge.state == "pending" and confirmed_id is None:
                return ApprovalRequired()
            if challenge.state != "approved" and not (
                challenge.state == "pending" and confirmed_id is not None
            ):
                raise PolicyError(ErrorCode.APPROVAL_DENIED)
            monthly: dict[str, tuple[int, int, int]] = {}
            omitted = 0
            observed = False
            recurring_rounded_credits = business_hours_credits = 0
            buckets: dict[tuple[str, Category], tuple[int, int, int]] = {}
            for statement in data:
                stored = StoredStatement.model_validate_json(self.box.decrypt(statement["payload"]))
                if stored.projection_version != 2:
                    raise PolicyError(ErrorCode.NO_STATEMENT)
                if (
                    stored.consent_key != key
                    or stored.account_key != statement["account"]
                    or iso_utc(stored.fetched_at) != statement["occurred_at"]
                    or iso_utc(stored.expires_at) != statement["expires_at"]
                    or stored.expires_at != cache_deadline(consent, stored.fetched_at)
                    or not stored.window.start <= window.start <= window.end <= stored.window.end
                ):
                    raise PolicyError(ErrorCode.STORAGE_UNAVAILABLE)
                for row in stored.rows:
                    if not window.start <= row.timestamp <= window.end:
                        continue
                    observed = True
                    recurring_rounded_credits += int(row.recurring_rounded_credit)
                    business_hours_credits += int(row.business_hours_credit)
                    month = row.timestamp.astimezone(INDIA_TIME).strftime("%Y-%m")
                    if row.category in {
                        Category.SENSITIVE_REDACTED,
                        Category.UNVERIFIED_EXTERNAL_TEXT,
                    }:
                        omitted += 1
                    elif tool != TOOL_NAME and tool != "verify_account_activity":
                        category = row.category
                        count, credits, debits = buckets.get((month, category), (0, 0, 0))
                        buckets[month, category] = (
                            count + 1,
                            credits + (row.paise if row.credit else 0),
                            debits + (0 if row.credit else row.paise),
                        )
                    elif row.credit and tool == TOOL_NAME:
                        amount, count, salary = monthly.get(month, (0, 0, 0))
                        monthly[month] = (
                            amount + row.paise,
                            count + 1,
                            salary
                            + int(row.template_match and row.category is Category.SALARY_LIKE),
                        )
            release_at = datetime.now(UTC)
            self.authenticate_scope(db, session, release_at, tool)
            if release_at >= challenge.expires_at or any(
                iso_utc(release_at) >= row["expires_at"] for row in data
            ):
                raise PolicyError(ErrorCode.CONSENT_EXPIRED)
            consumed = challenge.model_copy(update={"state": "consumed"})
            db.execute(
                "UPDATE approvals SET payload=? WHERE id=?",
                (self.box.encrypt(consumed.model_dump_json().encode()), challenge.id),
            )
            if confirmed_id is not None and challenge.state == "pending":
                append_receipt(
                    db,
                    ReceiptDraft(
                        timestamp=release_at,
                        operation="approval",
                        outcome="allow",
                        consent_ref=key,
                        consent_revision=snapshot.sequence,
                    ),
                    self.key,
                )
            receipt = append_receipt(
                db,
                ReceiptDraft(
                    timestamp=release_at,
                    operation=operation,
                    outcome="allow",
                    consent_ref=key,
                    consent_revision=snapshot.sequence,
                ),
                self.key,
            )
            if tool != TOOL_NAME:
                return EvidenceSummary(
                    purpose=consent.flow,
                    window=window,
                    observed_activity=observed,
                    verified_accounts=len(data) if tool == "verify_account_activity" else None,
                    recurring_rounded_credits=recurring_rounded_credits
                    if tool == "get_cashflow_evidence"
                    else None,
                    business_hours_credits=business_hours_credits
                    if tool == "get_cashflow_evidence"
                    else None,
                    omitted_rows=omitted if tool != "verify_account_activity" else 0,
                    receipt_sequence=receipt.sequence,
                    buckets=tuple(
                        EvidenceBucket(
                            month=month,
                            category=category.value,
                            count=count,
                            credit_paise=credits,
                            debit_paise=debits,
                        )
                        for (month, category), (count, credits, debits) in sorted(buckets.items())
                    ),
                )
            return IncomeSummary(
                window=window,
                omitted_rows=omitted,
                receipt_sequence=receipt.sequence,
                months=tuple(
                    IncomeMonth(
                        month=month,
                        observed_credits_paise=total,
                        credit_count=count,
                        salary_template_credit_count=salary,
                    )
                    for month, (total, count, salary) in sorted(monthly.items())
                ),
            )

    def view(self, now: datetime) -> dict[str, object]:
        with self.transaction(write=False) as db:
            events = db.execute(
                "SELECT payload FROM receipts ORDER BY sequence DESC LIMIT 25"
            ).fetchall()
            totals = db.execute("SELECT outcome,total FROM receipt_totals").fetchall()
            suspended = db.execute(
                "SELECT suspended FROM gateway_control WHERE singleton=1"
            ).fetchone()
            live = db.execute(
                "SELECT COUNT(*) FROM statements WHERE expires_at>?", (iso_utc(now),)
            ).fetchone()[0]
        return {
            "events": [
                ProcessingReceipt.model_validate_json(row[0]).model_dump(
                    mode="json", exclude={"consent_ref"}
                )
                for row in events
            ],
            "totals": {row["outcome"]: row["total"] for row in totals},
            "available_statements": live,
            "suspended": bool(suspended and suspended[0]),
        }

    def verify(
        self, trusted_head: str | None = None, trusted_sequence: int | None = None
    ) -> tuple[bool, int, str]:
        with self.transaction(write=False) as db:
            db.execute("BEGIN")
            latest = db.execute(
                "SELECT sequence,entry_hash FROM receipts ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            size, head = (latest["sequence"], latest["entry_hash"]) if latest else (0, GENESIS)
            anchored = trusted_head is None or hmac.compare_digest(trusted_head, head)
            if trusted_sequence is not None:
                row = db.execute(
                    "SELECT entry_hash FROM receipts WHERE sequence=?", (trusted_sequence,)
                ).fetchone()
                checkpoint = GENESIS if trusted_sequence == 0 else row["entry_hash"] if row else ""
                anchored = bool(trusted_head and hmac.compare_digest(trusted_head, checkpoint))
            rows = db.execute("SELECT payload FROM receipts ORDER BY sequence")
            entries = (ProcessingReceipt.model_validate_json(row[0]) for row in rows)
            valid = verify_chain(entries, self.key, head)
        return valid and anchored, size, head

    def purge(self, now: datetime) -> None:
        timestamp = iso_utc(now)
        with self.transaction() as db:
            db.execute("DELETE FROM approvals WHERE expires_at<=?", (timestamp,))
            db.execute("DELETE FROM statements WHERE expires_at<=?", (timestamp,))
            db.execute("DELETE FROM fetch_grants WHERE expires_at<=?", (timestamp,))
            for table in ("fetches", "deliveries"):
                db.execute(
                    f"DELETE FROM {table} WHERE consent IN (SELECT id FROM consents WHERE expires_at<=?)",
                    (timestamp,),
                )
            db.execute("DELETE FROM consents WHERE expires_at<=?", (timestamp,))
        with self.transaction(write=False) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

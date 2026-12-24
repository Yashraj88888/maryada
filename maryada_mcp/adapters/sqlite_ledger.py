import sqlite3

from maryada_mcp.core.receipt_ledger import (
    GENESIS,
    ProcessingReceipt,
    ReceiptDraft,
    seal_receipt,
)


def initialize_ledger(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS receipts (
            sequence INTEGER PRIMARY KEY,
            entry_hash TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL
        )"""
    )

    db.execute(
        """CREATE TABLE IF NOT EXISTS receipt_totals (
            outcome TEXT PRIMARY KEY,
            total INTEGER NOT NULL
        )"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS count_receipt AFTER INSERT ON receipts
        BEGIN
            INSERT INTO receipt_totals(outcome,total)
            VALUES (json_extract(NEW.payload, '$.outcome'), 1)
            ON CONFLICT(outcome) DO UPDATE SET total=total+1;
        END"""
    )


def append_receipt(
    db: sqlite3.Connection, draft: ReceiptDraft, receipt_key: bytes
) -> ProcessingReceipt:
    previous = db.execute(
        "SELECT sequence, entry_hash FROM receipts ORDER BY sequence DESC LIMIT 1"
    ).fetchone()
    sequence, digest = (previous[0], previous[1]) if previous else (0, GENESIS)
    receipt = seal_receipt(draft, sequence + 1, digest, receipt_key)
    db.execute(
        "INSERT INTO receipts(sequence, entry_hash, payload) VALUES (?, ?, ?)",
        (receipt.sequence, receipt.entry_hash, receipt.model_dump_json()),
    )
    return receipt

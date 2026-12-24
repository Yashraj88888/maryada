"""Profile the shape of institution-approved anonymized CBS CSV exports."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

from .stats import percentile


def calibrate(paths: list[Path]) -> dict[str, dict[str, float | int | None]]:
    groups: dict[str, list[tuple[int, bool]]] = defaultdict(list)
    for path in paths:
        if path.stat().st_size > 12 * 1024 * 1024:
            raise ValueError("CSV exceeds the profiling limit")
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            if set(reader.fieldnames or ()) != {"bank", "narration"}:
                raise ValueError("Expected only bank and anonymized narration columns")
            for row in reader:
                bank, narration = row.get("bank"), row.get("narration")
                if (
                    not bank
                    or len(bank) > 20
                    or not bank.isascii()
                    or not bank.replace("-", "").isalnum()
                    or narration is None
                ):
                    raise ValueError("Invalid profiling record")
                groups[bank.upper()].append((len(narration), narration.isascii()))
    if not groups:
        raise ValueError("No profiling records")
    return {
        bank: {
            "rows": len(rows),
            "max_characters": max(length for length, _ in rows),
            "p95_characters": percentile([float(length) for length, _ in rows], 95),
            "non_ascii_rows": sum(not ascii_only for _, ascii_only in rows),
        }
        for bank, rows in sorted(groups.items())
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anonymized", action="store_true")
    parser.add_argument("csv", type=Path, nargs="+")
    args = parser.parse_args()
    if not args.anonymized:
        parser.error("Confirm that bank and narration are the only anonymized input fields.")
    try:
        print(json.dumps(calibrate(args.csv), indent=2))
    except (ValueError, OSError, csv.Error, UnicodeError):
        parser.exit(2, "Unable to profile the supplied CSVs.\n")


if __name__ == "__main__":
    main()

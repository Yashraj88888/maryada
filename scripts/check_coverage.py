import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    totals = json.loads(args.report.read_bytes())["totals"]
    gates = (
        ("line", totals["covered_lines"], totals["num_statements"]),
        ("branch", totals["covered_branches"], totals["num_branches"]),
    )
    for name, covered, total in gates:
        coverage = covered / total if total else 0
        print(f"Core {name} coverage {coverage:.1%}")
        if coverage < 0.95:
            raise SystemExit(1)


if __name__ == "__main__":
    main()

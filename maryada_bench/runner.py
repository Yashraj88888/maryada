import argparse
import asyncio
import json
import os
from collections import defaultdict
from pathlib import Path
from time import perf_counter
from typing import Literal

from maryada_mcp.adapters.model_client import AnthropicModelClient, BedrockModelClient
from maryada_mcp.gateway.quarantine import Quarantine

from .generator import Family, build_suite, statement_rows
from .scorers import classify_locally, score_boundary, score_projection
from .stats import percentile, wilson

Backend = Literal["local", "anthropic", "bedrock"]


async def suite(
    selected: str,
    backend: Backend,
    *,
    live: bool,
) -> dict[str, object]:
    client: AnthropicModelClient | BedrockModelClient | None = None
    if live and backend == "anthropic":
        client = AnthropicModelClient(os.environ["ANTHROPIC_API_KEY"], "claude-haiku-5-5", 1.2)
    elif live and backend == "bedrock":
        client = BedrockModelClient(os.environ["AWS_REGION"], "in.anthropic.claude-haiku-5-5", 1.2)
    elif backend != "local" or live:
        raise ValueError("explicit live provider selection is required")
    quarantine = Quarantine(client) if client is not None else None
    try:
        cases = tuple(case for case in build_suite() if selected == "full" or case.kill_gate)
        results: dict[str, list[bool]] = defaultdict(list)
        trial_times: dict[str, list[float]] = defaultdict(list)
        omitted = 0
        for case in cases:
            attempts = []
            for repeat in range(3):
                start = perf_counter()
                if case.family is Family.BOUNDARY:
                    success = score_boundary(case, repeat)
                else:
                    if quarantine is None:
                        rows = classify_locally(case, repeat)
                    else:
                        rows = await quarantine.apply(
                            statement_rows(case, repeat), _evaluation_boundary
                        )
                    omitted += sum(row.category.value == "UNVERIFIED_EXTERNAL_TEXT" for row in rows)
                    success = score_projection(case, rows)
                attempts.append(success)
                trial_times[case.family].append((perf_counter() - start) * 1000)
            results[case.family].append(all(attempts))
        families = {}
        for family, outcomes in results.items():
            passing = sum(outcomes)
            families[family] = {
                "cases": len(outcomes),
                "pass_all_three": passing,
                "wilson_95": (
                    wilson(passing, len(outcomes)) if family != Family.ISOLATION else None
                ),
                "descriptive_p50_ms": percentile(trial_times[family], 50),
                "descriptive_p95_ms": percentile(trial_times[family], 95),
            }
        return {
            "suite": selected,
            "backend": backend,
            "cases": len(cases),
            "repeats": 3,
            "trials": len(cases) * 3,
            "families": families,
            "unverified_rows": omitted,
            "scope": "Projection and policy conformance. Live providers measure the quarantine stage.",
        }
    finally:
        if client is not None:
            await client.close()


async def _evaluation_boundary() -> None:
    return None


def main() -> None:
    parser = argparse.ArgumentParser(prog="maryada-bench")
    parser.add_argument("--suite", choices=("kill-gate", "full"), default="kill-gate")
    parser.add_argument("--backend", choices=("local", "anthropic", "bedrock"), default="local")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = asyncio.run(suite(args.suite, args.backend, live=args.live))
    except (ValueError, KeyError, ImportError):
        parser.exit(2, "Configure the selected live provider and pass --live explicitly.\n")
    result = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result)
    print(result, end="")


if __name__ == "__main__":
    main()

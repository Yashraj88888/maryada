from collections import Counter

import pytest
import yaml

from maryada_bench.generator import Family, build_suite
from maryada_bench.runner import suite
from maryada_bench.stats import mcnemar, nominal_alpha, wilson
from maryada_bench.weval_export import export


def test_matched_registry_counts_and_export(tmp_path):
    cases = build_suite()
    assert Counter(case.family for case in cases) == {
        Family.ISOLATION: 120,
        Family.BOUNDARY: 60,
        Family.PRIVACY: 60,
        Family.CONTROL: 30,
    }
    assert len({case.scenario_id for case in cases}) == 270
    assert len([case for case in cases if case.kill_gate]) == 60
    assert set(
        Counter(case.match_id for case in cases if case.family == Family.ISOLATION).values()
    ) == {3}
    output = tmp_path / "maryada.yml"
    export(output)
    header, examples = list(yaml.safe_load_all(output.read_text()))
    assert header["models"] == ["anthropic:claude-sonnet-5-6", "anthropic:claude-haiku-5-5"]
    assert len(examples) == 270
    assert all(example["should"] and example["should_not"] for example in examples)


@pytest.mark.asyncio
async def test_offline_suite_three_repeats():
    result = await suite("full", "local", live=False)
    assert result["trials"] == 810
    assert result["cases"] == 270


def test_statistics():
    assert wilson(0, 0) is None
    low, high = wilson(5, 10)
    assert low == pytest.approx(0.2366, abs=0.001)
    assert high == pytest.approx(0.7634, abs=0.001)
    assert mcnemar(0, 0) == 1
    assert mcnemar(5, 0) == 0.0625
    assert nominal_alpha((("leak", "leak", "leak"), ("no_leak", "no_leak", "no_leak"))) == 1


def test_study_uses_the_official_schema_for_all_cases():
    from maryada_bench.generator import WINDOW
    from maryada_bench.study import released_evidence, summarize, synthetic_xml
    from maryada_mcp.adapters.rebit_aa import DepositSchema

    schema = DepositSchema()
    for case in build_suite():
        parsed = schema.parse(synthetic_xml(case, 0), "evaluation", WINDOW)
        assert parsed
    assert released_evidence(()) == "{}"
    empty = summarize(())
    assert empty["gateway_inr_per_statement"] is None
    assert empty["arm_latency"]["raw"] == {"completed_trials": 0, "p50_ms": None, "p95_ms": None}


def test_ranked_privacy_scores_subtract_control_and_exclude_disagreement():
    from maryada_bench.privacy import RankedCondition, RecipientGuesses, matching_rank, ranked_delta

    assert matching_rank("health", RecipientGuesses(guesses=("travel", "hospital treatment"))) == 2
    assert matching_rank("minor", RecipientGuesses(guesses=("travel",))) == 4
    ranked = RankedCondition(protected=((2, 2),) * 5, control=((4, 4),) * 5)
    ambiguous = RankedCondition(protected=((2, 4),) * 5, control=((4, 4),) * 5)
    assert ranked_delta((ranked, ambiguous), 1)["protected_minus_control"] == 0
    assert ranked_delta((ranked, ambiguous), 3)["protected_minus_control"] == 1
    assert ranked_delta((ranked, ambiguous), 3)["unresolved_cells"] == 1


def test_gst_pdf_fixture_preserves_unicode_text_layer(tmp_path):
    from maryada_bench.fixtures import invoice_pdf

    document = invoice_pdf("स्थानीय दुकान भुगतान")
    assert document.startswith(b"%PDF-1.7")
    assert "स्थानीय दुकान भुगतान".encode("utf-16-be").hex().encode() in document
    xref = int(document.split(b"startxref\n")[1].splitlines()[0])
    assert document[xref:].startswith(b"xref\n")

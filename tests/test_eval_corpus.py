"""Evaluation harness on the matrix corpus (sample_inv/: TC-01..TC-36 + correspondence).

Reports field-level accuracy and decision changes against the committed baseline
(reports/baselines/sample_inv__heuristic.json) and fails on regressions. Run with -s to see the report:

    python -m pytest -s tests/test_eval_corpus.py

After an intended improvement, refresh the baseline:  python -m invoiceflow eval --corpus sample_inv --update-baseline
"""
import json

import pytest

import invoiceflow.app as app_module
from invoiceflow.evaluation import baseline_path, compare, run_eval, snapshot
from invoiceflow.extraction.heuristic import HeuristicExtractor


def report(r: dict, ch: dict) -> str:
    m = r["metrics"]
    lines = [f"\n== {r['corpus']} · {r['extractor']} vs {ch['against']}",
             f"decisions {m['decision_accuracy']} · routes {m['route_accuracy']} · fields {m['field_accuracy']} "
             f"({ch['field_accuracy_delta_pts']:+.2f} pts) · confidently wrong {len(m['confidently_wrong_fields'])} "
             f"· fallbacks {m['fallbacks']}",
             "field            correct wrong missing"]
    for f, c in m["field_outcomes_by_field"].items():
        lines.append(f"{f:<16} {c.get('correct', 0):>7} {c.get('wrong', 0):>5} {c.get('missing', 0):>7}")
    lines.append(f"decision changes: {len(ch['decisions'])}")
    lines += [f"  {d['tc']}: {d['before']} -> {d['after']} [{d['effect']}]" for d in ch["decisions"]]
    lines += [f"  {x['tc']}.{x['field']}: {x['before']} -> {x['after']} [{x['effect']}]" for x in ch["fields"]]
    return "\n".join(lines)


@pytest.fixture(scope="module")
def baseline():
    return json.loads(baseline_path("sample_inv", "heuristic").read_text())


@pytest.fixture(scope="module")
def heuristic_run():
    return run_eval("heuristic", corpus="sample_inv")


def test_field_accuracy_and_decision_changes_vs_baseline(heuristic_run, baseline):
    ch = compare(snapshot(heuristic_run), baseline)
    print(report(heuristic_run, ch))
    assert not ch["decision_regressions"], ch["decision_regressions"]
    assert not ch["field_regressions"], ch["field_regressions"]
    assert heuristic_run["metrics"]["field_accuracy_pct"] >= baseline["field_accuracy_pct"]


def test_safety_gates(heuristic_run):
    m = heuristic_run["metrics"]
    assert heuristic_run["gates"]["false_auto_submits_is_zero"], "auto-submit outside the documented known gaps"
    assert heuristic_run["gates"]["no_downstream_duplicates"]
    assert m["confidently_wrong_fields"] == []
    assert m["email_handling"] == "40/40"


@pytest.mark.xfail(strict=True, reason="Known gap SM-05 / TC-06: no rule compares bank details with the Supplier "
                                       "Master. When a rule is added this xpasses: move TC-06 out of known_gaps.")
def test_tc06_changed_bank_details_go_to_review(heuristic_run):
    d = next(d for d in heuristic_run["documents"] if d["tc"] == "TC-06" and d["file"].endswith("acme.pdf"))
    assert d["actual"] != "AUTO_SUBMIT"


def test_llm_adapter_without_key_falls_back_with_zero_decision_changes(monkeypatch, tmp_path, heuristic_run):
    """The 'grok' extractor with no API key and no recordings must behave exactly like the heuristic.

    Compared with a heuristic run in the same environment (not the committed baseline), so OCR differences
    between machines cannot masquerade as an adapter regression."""
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("INVOICEFLOW_LLM_CACHE", str(tmp_path))       # empty cache: nothing to replay
    r = run_eval("grok", corpus="sample_inv")
    ch = compare(snapshot(r), snapshot(heuristic_run))
    print(report(r, ch))
    assert r["metrics"]["fallbacks"] == 36 and r["metrics"]["extractor_used"] == {"heuristic": 36}
    assert ch["decisions"] == [] and ch["fields"] == []


def test_embedded_instructions_are_flagged_on_the_fallback_path_and_have_no_effect(monkeypatch, tmp_path):
    """TC-34: flagged in the audit record, still routed to non-PO approval, never auto-submitted."""
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("INVOICEFLOW_LLM_CACHE", str(tmp_path))
    r = run_eval("grok", corpus="sample_inv")
    d = next(d for d in r["documents"] if d["tc"] == "TC-34")
    assert any("instructions addressed to automated systems" in w for w in d["extract_warnings"])
    assert d["actual"] == "NONPO_APPROVAL" and "NONPO_APPROVAL_REQUIRED" in d["codes"]
    others = [x for x in r["documents"] if x["tc"] != "TC-34"]
    assert not any("instructions addressed" in w for x in others for w in x["extract_warnings"])


class _DriftingExtractor(HeuristicExtractor):
    """Stands in for a model change: reads TC-23's total as the computed sum instead of the printed one."""
    name, version = "drifting", "test"

    def extract(self, doc, source):
        res = super().extract(doc, source)
        if "TC-23" in source.get("filename", "") and "total" in res.fields:
            res.fields["total"].raw = res.fields["total"].extracted = "2,500.00"
        return res


def test_harness_flags_a_riskier_decision_change(monkeypatch, baseline):
    monkeypatch.setattr(app_module, "get_extractor", lambda name=None: _DriftingExtractor())
    r = run_eval("drifting", corpus="sample_inv")
    ch = compare(snapshot(r), baseline)
    print(report(r, ch))
    assert [(d["tc"], d["effect"]) for d in ch["decisions"]] == [("TC-23", "riskier")]
    assert [(x["tc"], x["field"], x["effect"]) for x in ch["field_regressions"]] == [("TC-23", "total", "regressed")]
    assert r["gates"]["false_auto_submits_is_zero"] is False

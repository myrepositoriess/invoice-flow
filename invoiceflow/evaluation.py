"""Golden-set evaluation on the matrix corpus (sample_inv/: TC-01..TC-39 + correspondence). Three levels, one command:

    python -m invoiceflow eval                                   # matrix corpus, heuristic -> reports/eval_report.md
    python -m invoiceflow eval --extractor replay --against heuristic
    python -m invoiceflow eval --update-baseline
    python -m invoiceflow eval --corpus demo                     # smoke run over the unit-test fixtures (data/demo)

  1. Extraction  - field-level accuracy vs ground truth, split into correct / wrong / missing (abstained).
                   CONFIDENTLY WRONG = a wrong value the system trusted (confidence >= threshold): the failure
                   that matters, because nothing downstream would question it. Plus calibration and, for the
                   LLM extractor, how often it fell back to the heuristic.
  2. Decision    - first routing decision vs the expected route AND the reason codes the matrix requires
                   (eval_plan.json). Safety gate: FALSE AUTO-SUBMITS (must be 0, apart from documented known gaps).
  3. Change      - decision and field changes against a saved baseline (another extractor, or the previous run).
                   A change is classified fixed / regressed / riskier (became auto-submit) / changed.
  4. Business    - STP rate, exceptions by route, duplicates prevented, downstream duplicates created (must be 0),
                   and an illustrative AP-effort estimate (assumptions are printed, not hidden).

Exit code is non-zero if a gate fails, so it can gate every rule, prompt, model or extractor change
(tests/test_eval_corpus.py runs the same gates under pytest).
The harness only drives the public app (ingest -> run) and reads results; it never changes rules or routing.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .app import build_app
from .config import CONFIDENCE_THRESHOLD, ROOT
from .models import Invoice
from . import rules

MANUAL_MIN_PER_INVOICE = 12      # assumption: today's fully manual handling time
REVIEW_MIN_PER_EXCEPTION = 4     # assumption: time to clear one exception with evidence pre-assembled

COMPARE = ["supplier_id", "invoice_number", "invoice_date", "po_number", "legal_entity", "currency", "subtotal",
           "tax", "total"]
CORPORA = {
    "sample_inv": {"labels": ROOT / "sample_inv" / "labels.json", "inbox": ROOT / "sample_inv" / "inbox",
                   "plan": ROOT / "sample_inv" / "eval_plan.json"},
    "demo": {"labels": ROOT / "data" / "demo" / "labels.json", "inbox": ROOT / "data" / "inbox", "plan": None},
}
DEFAULT_CORPUS = "sample_inv"
BASELINES = ROOT / "reports" / "baselines"


def _key(s) -> str:
    return "".join(ch for ch in str(s).upper() if ch.isalnum())


def _eq(field: str, a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if field == "invoice_number":      # the business key compares normalized numbers ('inv 2026 2001' == 'INV-2026-2001')
        return _key(a) == _key(b)
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except Exception:
        return str(a).strip().upper() == str(b).strip().upper()


def _attachments(inbox_file: Path) -> list[str]:
    return [a["filename"] for a in json.loads(inbox_file.read_text()).get("attachments", [])]


def _run_batch(files: list[Path], labels: dict, extractor: str | None):
    app = build_app(var=Path(tempfile.mkdtemp(prefix="invoiceflow-eval-")), extractor=extractor, reset=True,
                    notifier="off")
    names = {a for f in files for a in _attachments(f)}
    for fname, lab in labels["documents"].items():
        if lab.get("fault") and fname in names:
            app.ent.p2p.inject_fault(lab["fault"], _key(lab["fields"]["invoice_number"]))
    results = {f.name: app.ingest_file(f)["status"] for f in files}
    app.run(ignore_schedule=True)
    return app, results


def run_eval(extractor: str | None = None, corpus: str = DEFAULT_CORPUS) -> dict:
    spec = CORPORA[corpus]
    labels = json.loads(spec["labels"].read_text())
    plan = json.loads(spec["plan"].read_text()) if spec["plan"] else {}
    cases_plan, known_gaps = plan.get("cases", {}), plan.get("known_gaps", {})
    files = sorted(spec["inbox"].glob("*.json"))
    tc_of = {fname: lab.get("tc") for fname, lab in labels["documents"].items()}
    isolated = [f for f in files if any(tc_of.get(a) in plan.get("isolate", []) for a in _attachments(f))]
    batches = [[f for f in files if f not in isolated]] + [[f] for f in isolated]

    by_file, email_results, apps = {}, {}, []
    for batch in batches:
        app, res = _run_batch(batch, labels, extractor)
        apps.append(app)
        email_results.update(res)
        for c in app.store.list_cases():
            by_file[c["filename"]] = (app, c)
    extractor_name = apps[0].workflow.extractor.name + "@" + apps[0].workflow.extractor.version

    docs, field_hits, calib = [], Counter(), {"trusted": Counter(), "flagged": Counter()}
    field_status = {f: Counter() for f in COMPARE}
    confidently_wrong, fallbacks, used = [], 0, Counter()
    for fname, lab in labels["documents"].items():
        tc, cp = lab.get("tc"), cases_plan.get(lab.get("tc"), {})
        base = {"file": fname, "tc": tc, "req": cp.get("req", []), "expected": cp.get("expected_route", lab["expected_route"]),
                "label_note": cp.get("label_note"),
                "expected_codes": cp.get("expected_codes", []), "manual": cp.get("manual")}
        if fname not in by_file:
            docs.append({**base, "actual": "NO_CASE", "codes": [], "ok": False, "route_ok": False, "codes_ok": False,
                         "decision_ok": False, "fields": {}, "field_errors": ["no case created"]})
            continue
        app, case = by_file[fname]
        runs = app.store.step_runs(case["id"])
        decide_out = next((r["output"] for r in runs if r["step"] == "decide" and r["output"]), None)
        validate_out = next((r["output"] for r in runs if r["step"] == "validate" and r["output"]), None)
        extract_out = next((r["output"] for r in runs if r["step"] == "extract" and r["output"]), {})
        if case["state"] == "NOT_INVOICE":
            first, codes = "NOT_INVOICE", []
        else:
            first = (decide_out or {}).get("route", case["route"])
            # reason codes = the open rule results of the first validation (the rules' own output)
            codes = list((validate_out or {}).get("open_codes") or (decide_out or {}).get("reasons", []))
        used_by = (extract_out.get("extractor") or "").split("@")[0]
        warns = extract_out.get("warnings", [])
        fell_back = any(w.startswith("fallback:") for w in warns)
        if extract_out:
            used[used_by] += 1
            fallbacks += fell_back
        inv = Invoice(**app.store.get_case(case["id"])["invoice"])
        fields, wrong = {}, []
        for f in COMPARE:
            if f not in lab["fields"]:
                continue
            want, got = lab["fields"][f], inv.val(f)
            ok = _eq(f, got, want)
            fv = inv.fields.get(f)
            conf = fv.confidence if fv is not None and fv.raw is not None else None
            status = "correct" if ok else ("missing" if got is None else "wrong")
            fields[f] = {"want": want, "got": None if got is None else str(got), "status": status, "confidence": conf}
            field_hits[(f, ok)] += 1
            field_status[f][status] += 1
            if conf is not None:
                calib["trusted" if conf >= CONFIDENCE_THRESHOLD else "flagged"][ok] += 1
            # wrong AND trusted: a document field above the review threshold, or any wrong value on an auto-submit
            if status == "wrong" and ((conf is not None and conf >= CONFIDENCE_THRESHOLD) or first == "AUTO_SUBMIT"):
                confidently_wrong.append(f"{fname}:{f}")
            if not ok:
                wrong.append(f"{f}: got {got!r}, want {want!r}")
        if "line_count" in lab and case["state"] != "NOT_INVOICE" and len(inv.lines) != lab["line_count"]:
            wrong.append(f"line_count: got {len(inv.lines)}, want {lab['line_count']}")
        exp = base["expected"]
        route_ok = first == exp or (exp == "REVIEW" and first not in ("AUTO_SUBMIT", "NOT_INVOICE", "NO_CASE"))
        codes_ok = set(cp.get("expected_codes", [])) <= set(codes) and not (set(cp.get("forbidden_codes", [])) & set(codes))
        # Decision = what the matrix specifies: auto-submit vs human review, plus the required reason codes.
        # For a human-review expectation any review queue counts (the core ranks e.g. unreadable fields above
        # supplier issues on purpose); duplicates, non-invoices and auto-submits must match exactly.
        human = lambda r: r not in ("AUTO_SUBMIT", "NOT_INVOICE", "DUPLICATE", "NO_CASE")
        decision_ok = codes_ok and (route_ok or (human(exp) and human(first)))
        docs.append({**base, "case": case["id"], "actual": first, "codes": codes, "ok": route_ok, "route_ok": route_ok,
                     "codes_ok": codes_ok, "decision_ok": decision_ok, "fields": fields,
                     "field_errors": wrong, "final_state": case["state"], "extractor_used": used_by,
                     "fell_back": fell_back, "extract_warnings": warns, "known_gap": known_gaps.get(tc)})

    invoices = [d for d in docs if d["expected"] != "NOT_INVOICE"]  # expected = label route, or the plan's correction
    false_auto = [d for d in docs if d["actual"] == "AUTO_SUBMIT" and d["expected"] != "AUTO_SUBMIT"]
    unexplained_false_auto = [d for d in false_auto if not d.get("known_gap")]
    missed_stp = [d for d in docs if d["expected"] == "AUTO_SUBMIT" and d["actual"] != "AUTO_SUBMIT"]
    stp = [d for d in invoices if d["actual"] == "AUTO_SUBMIT"]
    p2p = [i for a in apps for i in a.ent.p2p.all_invoices()]
    keys = Counter((i["supplier_id"], i["legal_entity"], i["invoice_number_normalized"]) for i in p2p)
    downstream_dupes = sum(n - 1 for n in keys.values() if n > 1)
    prevented = sum(1 for d in docs if d["actual"] == "DUPLICATE") + sum(
        1 for s in email_results.values() if s == "duplicate_event_ignored")
    email_ok = {k: email_results.get(k) == v for k, v in labels["emails"].items()}
    total_fields = sum(field_hits.values())
    correct_fields = sum(n for (f, ok), n in field_hits.items() if ok)
    exceptions = len(invoices) - len(stp)

    def acc(c: Counter) -> str:
        n = c[True] + c[False]
        return f"{c[True]}/{n} ({100 * c[True] / n:.0f}%)" if n else "n/a"

    return {
        "corpus": corpus,
        "ruleset": rules.ruleset_version(),
        "extractor": extractor_name,
        "documents": docs,
        "emails": {k: {"expected": labels["emails"][k], "actual": email_results.get(k), "ok": v}
                   for k, v in email_ok.items()},
        "metrics": {
            "route_accuracy": f"{sum(d['route_ok'] for d in docs)}/{len(docs)}",  # exact review queue
            "decision_accuracy": f"{sum(d['decision_ok'] for d in docs)}/{len(docs)}",
            "false_auto_submits": len(false_auto),
            "false_auto_submits_known_gaps": [d["tc"] or d["file"] for d in false_auto if d.get("known_gap")],
            "missed_stp": len(missed_stp),
            "field_accuracy": f"{correct_fields}/{total_fields} ({100 * correct_fields / max(total_fields, 1):.1f}%)",
            "field_accuracy_pct": round(100 * correct_fields / max(total_fields, 1), 2),
            "field_accuracy_by_field": {f: acc(Counter({True: field_hits[(f, True)], False: field_hits[(f, False)]}))
                                        for f in COMPARE},
            "field_outcomes_by_field": {f: dict(field_status[f]) for f in COMPARE},
            "confidently_wrong_fields": confidently_wrong,
            "calibration_trusted_fields": acc(calib["trusted"]),
            "calibration_flagged_fields": acc(calib["flagged"]),
            "extractor_used": dict(used),
            "fallbacks": fallbacks,
            "stp_rate": f"{len(stp)}/{len(invoices)} ({100 * len(stp) / len(invoices):.0f}%)",
            "exceptions_by_route": dict(Counter(d["actual"] for d in invoices if d["actual"] != "AUTO_SUBMIT")),
            "duplicates_prevented": prevented,
            "downstream_duplicates_created": downstream_dupes,
            "email_handling": f"{sum(email_ok.values())}/{len(email_ok)}",
            "illustrative_ap_minutes": {
                "manual_baseline": len(invoices) * MANUAL_MIN_PER_INVOICE,
                "with_invoice_flow": exceptions * REVIEW_MIN_PER_EXCEPTION,
                "assumptions": f"{MANUAL_MIN_PER_INVOICE} min/invoice manual, "
                               f"{REVIEW_MIN_PER_EXCEPTION} min/exception with evidence pre-assembled",
            },
        },
        "gates": {"false_auto_submits_is_zero": len(unexplained_false_auto) == 0,
                  "no_downstream_duplicates": downstream_dupes == 0},
    }


# ---------------- baselines and change detection ----------------

def snapshot(r: dict) -> dict:
    """The part of a run that a later run is compared against."""
    return {"corpus": r["corpus"], "extractor": r["extractor"], "ruleset": r["ruleset"],
            "field_accuracy_pct": r["metrics"]["field_accuracy_pct"],
            "documents": {d["file"]: {"tc": d["tc"], "route": d["actual"], "codes": sorted(d["codes"]),
                                      "decision_ok": d["decision_ok"],
                                      "fields": {f: v["status"] for f, v in d.get("fields", {}).items()}}
                          for d in r["documents"]}}


def baseline_path(corpus: str, name: str) -> Path:
    return BASELINES / f"{corpus}__{name}.json"


def compare(current: dict, base: dict) -> dict:
    """Decision and field changes from `base` to `current` (both snapshots)."""
    decisions, fields = [], []
    for f, now in current["documents"].items():
        was = base["documents"].get(f)
        if was is None:
            continue
        if (now["route"], now["codes"]) != (was["route"], was["codes"]):
            if now["route"] == "AUTO_SUBMIT" and not now["decision_ok"]:
                effect = "riskier"
            elif was["decision_ok"] and not now["decision_ok"]:
                effect = "regressed"
            elif now["decision_ok"] and not was["decision_ok"]:
                effect = "fixed"
            else:
                effect = "changed"
            decisions.append({"file": f, "tc": now["tc"], "before": f"{was['route']} {','.join(was['codes'])}".strip(),
                              "after": f"{now['route']} {','.join(now['codes'])}".strip(), "effect": effect})
        for field, st in now["fields"].items():
            before = was["fields"].get(field)
            if before and before != st:
                effect = "fixed" if st == "correct" else "regressed" if before == "correct" else "changed"
                fields.append({"file": f, "tc": now["tc"], "field": field, "before": before, "after": st,
                               "effect": effect})
    return {"against": base["extractor"], "decisions": decisions, "fields": fields,
            "field_accuracy_delta_pts": round(current["field_accuracy_pct"] - base["field_accuracy_pct"], 2),
            "decision_regressions": [d for d in decisions if d["effect"] in ("regressed", "riskier")],
            "field_regressions": [x for x in fields if x["effect"] == "regressed"]}


# ---------------- report ----------------

def render_markdown(r: dict, changes: dict | None = None) -> str:
    m = r["metrics"]
    out = ["# Invoice Flow evaluation", "",
           f"Corpus `{r['corpus']}` · extractor `{r['extractor']}` · ruleset `{r['ruleset']}`", "",
           "## Gates (CI fails if any is false)", "",
           f"- False auto-submits = 0 (excluding documented known gaps): **{r['gates']['false_auto_submits_is_zero']}** "
           f"({m['false_auto_submits']} total; known gaps: {', '.join(m['false_auto_submits_known_gaps']) or 'none'})",
           f"- No duplicate invoices created downstream: **{r['gates']['no_downstream_duplicates']}** "
           f"({m['downstream_duplicates_created']})"]
    if "no_decision_regressions" in r["gates"]:
        out.append(f"- No decision regressions vs `{changes['against']}`: **{r['gates']['no_decision_regressions']}**")
    out += ["", "## Headline metrics", "", "| Metric | Value |", "|---|---|"]
    for k in ("route_accuracy", "decision_accuracy", "missed_stp", "field_accuracy", "calibration_trusted_fields",
              "calibration_flagged_fields", "stp_rate", "duplicates_prevented", "email_handling", "fallbacks"):
        out.append(f"| {k.replace('_', ' ')} | {m[k]} |")
    out.append(f"| confidently wrong fields | {len(m['confidently_wrong_fields'])} |")
    ap = m["illustrative_ap_minutes"]
    out += [f"| AP minutes, manual baseline → with Invoice Flow (illustrative) | {ap['manual_baseline']} → "
            f"{ap['with_invoice_flow']} |", "", f"_Effort assumptions: {ap['assumptions']}. "
            "Replace with measured touch times from the pilot._", ""]
    if changes is not None:
        out += [f"## Changes vs `{changes['against']}`", "",
                f"Field accuracy {changes['field_accuracy_delta_pts']:+.2f} pts · "
                f"{len(changes['decisions'])} decision change(s) · {len(changes['fields'])} field change(s)", ""]
        if changes["decisions"]:
            out += ["| Test case | Before | After | Effect |", "|---|---|---|---|"]
            out += [f"| {d['tc'] or d['file']} | {d['before']} | {d['after']} | {d['effect']} |" for d in changes["decisions"]]
            out.append("")
        if changes["fields"]:
            out += ["| Test case | Field | Before | After | Effect |", "|---|---|---|---|---|"]
            out += [f"| {x['tc'] or x['file']} | {x['field']} | {x['before']} | {x['after']} | {x['effect']} |"
                    for x in changes["fields"]]
            out.append("")
    out += ["## Field accuracy by field", "", "| Field | Correct | Wrong | Missing |", "|---|---|---|---|"]
    for f, c in m["field_outcomes_by_field"].items():
        out.append(f"| {f} | {c.get('correct', 0)} | {c.get('wrong', 0)} | {c.get('missing', 0)} |")
    if m["confidently_wrong_fields"]:
        out += ["", "Confidently wrong: " + ", ".join(f"`{x}`" for x in m["confidently_wrong_fields"])]
    out += ["", "## Exceptions by route", "", "| Route | Count |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in sorted(m["exceptions_by_route"].items())]
    out += ["", "## Per document", "",
            "| Test case | Req | Expected | First decision | Reason codes | Decision | Field errors |",
            "|---|---|---|---|---|---|---|"]
    for d in r["documents"]:
        exp = d["expected"] + (f" ({', '.join(d['expected_codes'])})" if d.get("expected_codes") else "")
        mark = "✅" if d["decision_ok"] else ("⚠️ known gap" if d.get("known_gap") else "❌")
        out.append(f"| {d['tc'] or d['file']} | {', '.join(d.get('req', []))} | {exp} | {d['actual']} | "
                   f"{', '.join(d.get('codes', [])) or '—'} | {mark} | {'; '.join(d.get('field_errors', [])) or '—'} |")
    out += ["", "## Email-level handling", "", "| Email | Expected | Actual |", "|---|---|---|"]
    out += [f"| {k} | {v['expected']} | {v['actual']} |" for k, v in r["emails"].items()]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="invoiceflow eval")
    p.add_argument("--extractor", choices=["heuristic", "grok", "replay", "grok-only", "replay-only"])
    p.add_argument("--corpus", choices=sorted(CORPORA), default=DEFAULT_CORPUS)
    p.add_argument("--against", help="compare with reports/baselines/<corpus>__<NAME>.json (e.g. heuristic)")
    p.add_argument("--update-baseline", action="store_true", help="save this run as the baseline for its extractor")
    a = p.parse_args(argv or [])
    r = run_eval(a.extractor, a.corpus)
    snap = snapshot(r)
    name = (a.extractor or "heuristic")
    changes = None
    against = a.against or (name if baseline_path(a.corpus, name).exists() and not a.update_baseline else None)
    if against:
        changes = compare(snap, json.loads(baseline_path(a.corpus, against).read_text()))
        r["changes"] = changes
        r["gates"]["no_decision_regressions"] = not changes["decision_regressions"]
    if a.update_baseline:
        BASELINES.mkdir(parents=True, exist_ok=True)
        baseline_path(a.corpus, name).write_text(json.dumps(snap, indent=2) + "\n")
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    stem = "eval" if (a.corpus == DEFAULT_CORPUS and name == "heuristic") else f"eval_{a.corpus}_{name}"
    (reports / f"{stem}_report.md" if stem == "eval" else reports / f"{stem}.md").write_text(render_markdown(r, changes))
    (reports / ("eval_results.json" if stem == "eval" else f"{stem}.json")).write_text(json.dumps(r, indent=2, default=str))
    m = r["metrics"]
    print(f"corpus / extractor  {a.corpus} / {r['extractor']}")
    print(f"route accuracy      {m['route_accuracy']}   decision accuracy (route + reason codes) {m['decision_accuracy']}")
    print(f"false auto-submits  {m['false_auto_submits']}   known gaps {m['false_auto_submits_known_gaps']}   (gate: no others)")
    print(f"field accuracy      {m['field_accuracy']}   confidently wrong {len(m['confidently_wrong_fields'])}   fallbacks {m['fallbacks']}")
    print(f"calibration         trusted {m['calibration_trusted_fields']} | flagged {m['calibration_flagged_fields']}")
    print(f"STP rate            {m['stp_rate']}")
    if changes:
        print(f"vs {changes['against']:<16} field acc {changes['field_accuracy_delta_pts']:+.2f} pts; "
              f"{len(changes['decisions'])} decision change(s), {len(changes['decision_regressions'])} regression(s)")
    print(f"dupes prevented     {m['duplicates_prevented']}; downstream dupes created {m['downstream_duplicates_created']}"
          "   (gate: must be 0)")
    print(f"report              reports/{stem}{'_report' if stem == 'eval' else ''}.md")
    return 0 if all(r["gates"].values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

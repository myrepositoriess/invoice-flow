"""Golden-set evaluation. Three levels, one command:  python -m invoiceflow eval

  1. Extraction  - field-level accuracy vs ground truth, plus confidence calibration
                   (are fields we trust actually right more often than fields we don't?)
  2. Decision    - routing accuracy against the expected route for each scenario.
                   Headline safety metric: FALSE AUTO-SUBMITS (must be 0). Then missed STP.
  3. Business    - STP rate, exceptions by route, duplicates prevented, downstream duplicates created (must be 0),
                   and an illustrative AP-effort estimate (assumptions are printed, not hidden)

Exit code is non-zero if a safety gate fails, so this runs in CI on every rule, prompt or model change.
"""
from __future__ import annotations

import json
import sys
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .app import build_app, inbox_files
from .config import CONFIDENCE_THRESHOLD, ROOT
from .models import Invoice
from . import rules

MANUAL_MIN_PER_INVOICE = 12      # assumption: today's fully manual handling time
REVIEW_MIN_PER_EXCEPTION = 4     # assumption: time to clear one exception with evidence pre-assembled

COMPARE = ["supplier_id", "invoice_number", "invoice_date", "po_number", "legal_entity", "currency", "subtotal",
           "tax", "total"]


def _eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except Exception:
        return str(a).strip().upper() == str(b).strip().upper()


def run_eval(extractor: str | None = None) -> dict:
    labels = json.loads((ROOT / "data" / "golden" / "labels.json").read_text())
    var = Path(tempfile.mkdtemp(prefix="invoiceflow-eval-"))
    app = build_app(var=var, extractor=extractor, reset=True)
    for fname, lab in labels["documents"].items():
        if lab.get("fault"):
            inv_no = "".join(ch for ch in lab["fields"]["invoice_number"].upper() if ch.isalnum())
            app.ent.p2p.inject_fault(lab["fault"], inv_no)

    email_results = {f.name: app.ingest_file(f)["status"] for f in inbox_files()}
    app.run(ignore_schedule=True)

    by_file = {c["filename"]: c for c in app.store.list_cases()}
    docs, field_hits, calib = [], Counter(), {"trusted": Counter(), "flagged": Counter()}
    for fname, lab in labels["documents"].items():
        case = by_file.get(fname)
        if not case:
            docs.append({"file": fname, "expected": lab["expected_route"], "actual": "NO_CASE", "ok": False})
            continue
        if case["state"] == "NOT_INVOICE":
            first_decision = "NOT_INVOICE"
        else:
            first_decision = next((r["output"]["route"] for r in app.store.step_runs(case["id"])
                                   if r["step"] == "decide" and r["output"]), case["route"])
        inv = Invoice(**app.store.get_case(case["id"])["invoice"])
        wrong = []
        for f in COMPARE:
            if f not in lab["fields"]:
                continue
            ok = _eq(inv.val(f), lab["fields"][f])
            field_hits[(f, ok)] += 1
            fv = inv.fields.get(f)
            if fv is not None and fv.raw is not None:
                bucket = "trusted" if fv.confidence >= CONFIDENCE_THRESHOLD else "flagged"
                calib[bucket][ok] += 1
            if not ok:
                wrong.append(f"{f}: got {inv.val(f)!r}, want {lab['fields'][f]!r}")
        if "line_count" in lab and len(inv.lines) != lab["line_count"]:
            wrong.append(f"line_count: got {len(inv.lines)}, want {lab['line_count']}")
        docs.append({"file": fname, "case": case["id"], "expected": lab["expected_route"], "actual": first_decision,
                     "ok": first_decision == lab["expected_route"], "field_errors": wrong,
                     "final_state": case["state"]})

    invoices = [d for d in docs if d["expected"] != "NOT_INVOICE"]
    false_auto = [d for d in docs if d["actual"] == "AUTO_SUBMIT" and d["expected"] != "AUTO_SUBMIT"]
    missed_stp = [d for d in docs if d["expected"] == "AUTO_SUBMIT" and d["actual"] != "AUTO_SUBMIT"]
    stp = [d for d in invoices if d["actual"] == "AUTO_SUBMIT"]
    p2p = app.ent.p2p.all_invoices()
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
        "ruleset": rules.ruleset_version(),
        "extractor": app.workflow.extractor.name + "@" + app.workflow.extractor.version,
        "documents": docs,
        "emails": {k: {"expected": labels["emails"][k], "actual": email_results.get(k), "ok": v}
                   for k, v in email_ok.items()},
        "metrics": {
            "route_accuracy": f"{sum(d['ok'] for d in docs)}/{len(docs)}",
            "false_auto_submits": len(false_auto),
            "missed_stp": len(missed_stp),
            "field_accuracy": f"{correct_fields}/{total_fields} ({100 * correct_fields / max(total_fields, 1):.1f}%)",
            "field_accuracy_by_field": {f: acc(Counter({True: field_hits[(f, True)], False: field_hits[(f, False)]}))
                                        for f in COMPARE},
            "calibration_trusted_fields": acc(calib["trusted"]),
            "calibration_flagged_fields": acc(calib["flagged"]),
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
        "gates": {"false_auto_submits_is_zero": len(false_auto) == 0,
                  "no_downstream_duplicates": downstream_dupes == 0},
    }


def render_markdown(r: dict) -> str:
    m = r["metrics"]
    out = [f"# Invoice Flow evaluation", "",
           f"Extractor `{r['extractor']}` · ruleset `{r['ruleset']}`", "",
           "## Gates (CI fails if either is false)", "",
           f"- False auto-submits = 0: **{r['gates']['false_auto_submits_is_zero']}** ({m['false_auto_submits']})",
           f"- No duplicate invoices created downstream: **{r['gates']['no_downstream_duplicates']}** "
           f"({m['downstream_duplicates_created']})", "",
           "## Headline metrics", "", "| Metric | Value |", "|---|---|"]
    for k in ("route_accuracy", "missed_stp", "field_accuracy", "calibration_trusted_fields",
              "calibration_flagged_fields", "stp_rate", "duplicates_prevented", "email_handling"):
        out.append(f"| {k.replace('_', ' ')} | {m[k]} |")
    ap = m["illustrative_ap_minutes"]
    out += [f"| AP minutes, manual baseline → with Invoice Flow (illustrative) | {ap['manual_baseline']} → "
            f"{ap['with_invoice_flow']} |", "", f"_Effort assumptions: {ap['assumptions']}. "
            "Replace with measured touch times from the pilot._", "",
            "## Exceptions by route", "", "| Route | Count |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in sorted(m["exceptions_by_route"].items())]
    out += ["", "## Field accuracy by field", "", "| Field | Correct |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in m["field_accuracy_by_field"].items()]
    out += ["", "## Per document", "", "| File | Expected | First decision | OK | Final state | Field errors |",
            "|---|---|---|---|---|---|"]
    for d in r["documents"]:
        out.append(f"| {d['file']} | {d['expected']} | {d['actual']} | {'✅' if d['ok'] else '❌'} | "
                   f"{d.get('final_state', '')} | {'; '.join(d.get('field_errors', [])) or '—'} |")
    out += ["", "## Email-level handling", "", "| Email | Expected | Actual |", "|---|---|---|"]
    out += [f"| {k} | {v['expected']} | {v['actual']} |" for k, v in r["emails"].items()]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    extractor = None
    if argv and "--extractor" in argv:
        extractor = argv[argv.index("--extractor") + 1]
    r = run_eval(extractor)
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "eval_report.md").write_text(render_markdown(r))
    (reports / "eval_results.json").write_text(json.dumps(r, indent=2, default=str))
    m = r["metrics"]
    print(f"route accuracy      {m['route_accuracy']}")
    print(f"false auto-submits  {m['false_auto_submits']}   (gate: must be 0)")
    print(f"missed STP          {m['missed_stp']}")
    print(f"field accuracy      {m['field_accuracy']}")
    print(f"calibration         trusted {m['calibration_trusted_fields']} | flagged {m['calibration_flagged_fields']}")
    print(f"STP rate            {m['stp_rate']}")
    print(f"dupes prevented     {m['duplicates_prevented']}; downstream dupes created {m['downstream_duplicates_created']}"
          "   (gate: must be 0)")
    print(f"report              {reports / 'eval_report.md'}")
    return 0 if all(r["gates"].values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

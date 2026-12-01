"""Patterns in missed early-payment discounts: "this supplier keeps missing", "this route is where discounts die".

    discount_opportunities --> de-identified rows --+--> rule-based candidate patterns --+
                                                    |                                    +--> insights (stored per week)
                                                    +--> Grok: proposes patterns + words -+
                                                         grounding: every number is recomputed here

Design choices (the same philosophy as the extractor):
  * The model proposes, the code verifies. Grok returns patterns as a FILTER over the rows (supplier, route, legal
    entity, reason code, "received late") plus wording. The numbers shown to a manager (how many, how much, miss
    rate, streak, typical time in review) are always recomputed here from that filter. The model cannot invent a
    vendor, a count or an amount, and it never decides money or status.
  * A pattern is dropped when its filter names something that is not in the data, matches fewer than
    config.INSIGHT_MIN_MATCHES opportunities, is not actually mostly missed, or when its wording carries figures
    (digits, currency symbols): the wording is qualitative, the evidence is ours.
  * What leaves the platform is de-identified: supplier id, legal entity, route and reason codes, outcome and
    timing, savings. No documents, invoice numbers, supplier names, bank data or free text from an invoice. The
    only strings the model sees are codes that this system itself produced, so there is nothing to inject into.
  * No key, HTTP error, truncated or schema-invalid output, or no pattern surviving verification: the same
    candidate patterns are reported with templated wording (source "rules"). A model outage never blocks the weekly
    report. Responses are cached by (rows, prompt version, model), so a replay is free and deterministic.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Optional

from . import config
from .db import Store
from .discounts import CLAIMED, MISSED, DiscountService, _date, money, outcome_date, today
from .extraction.grok import ExtractorOutputError, ExtractorUnavailable, default_client, parse_response
from .extraction.schema import validate
from .models import utcnow

PROMPT_VERSION = "discount-insights-v1"
CACHE_DIR = config.DATA_DIR / "llm_cache"
LATE_WINDOW_PCT = 60            # an invoice that reaches AP with this much of the discount window gone is "late"
PATTERN_TYPES = ["repeated_supplier_miss", "late_invoice_arrival", "review_bottleneck", "entity_specific",
                 "reason_code_cluster", "other"]
# When two patterns explain exactly the same opportunities, keep the one that names the cause.
PRIORITY = ["late_invoice_arrival", "review_bottleneck", "reason_code_cluster", "entity_specific",
            "repeated_supplier_miss", "other"]
SEVERITIES = ["high", "medium", "low"]
FILTER_KEYS = ["supplier_id", "route", "legal_entity", "reason_code", "received_late"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS discount_insights(
  week_key TEXT PRIMARY KEY, generated_at TEXT, as_of TEXT, source TEXT, model TEXT, prompt_version TEXT,
  insights_json TEXT, notes_json TEXT, rows_considered INTEGER);
"""

SYSTEM = """You help an accounts-payable manager understand why early-payment discounts ("2/10 net 30") are missed.
You receive de-identified rows, one per discount opportunity that ended either claimed or missed, and candidate
patterns found by simple rules. Use only the rows. Rows hold codes, not text from any invoice.
Return patterns that explain MISSED discounts, each as a filter over the rows:
- filter keys: supplier_id, route, legal_entity, reason_code, received_late ("yes" or ""). Use "" for a key you do not
  filter on. Only use values that appear in the rows. Set at least one key.
- A pattern must be visible in several rows and must be mostly missed. Do not report one-offs. Fewer patterns, or none,
  is better than a weak one.
- pattern_type is one of: repeated_supplier_miss, late_invoice_arrival, review_bottleneck, entity_specific,
  reason_code_cluster, other. Prefer the type that names the cause.
- title, narrative and recommended_action are plain sentences with NO digits, percentages or currency amounts: the
  figures are computed separately and shown next to your text. Do not name people.
- recommended_action is an operational step for the AP team (prioritise, chase, escalate, agree terms with the
  supplier). Never suggest skipping validation, approvals or any control.
- severity: high when many discounts or a lot of money is involved, otherwise medium or low."""

RULE_TEXT = {
    "repeated_supplier_miss": (
        "{who} keeps missing early-payment discounts",
        "Most of this supplier's discounts expired unclaimed, repeatedly and recently.",
        "Find out why its invoices are not paid inside the discount window and move them to the front of the queue."),
    "late_invoice_arrival": (
        "{who}: invoices reach AP late in the discount window",
        "Most of the discount window has already passed by the time these invoices are received, so the discount "
        "is missed even when processing is quick.",
        "Ask the supplier to invoice on delivery and send invoices electronically, or agree that the discount period "
        "runs from the receipt date."),
    "review_bottleneck": (
        "{who}: invoices held in {route} review miss their discounts",
        "Invoices that stop at this review route wait longer than the discount window allows.",
        "Work these exceptions first and agree the fix (for example a purchase-order update) before the window closes."),
    "entity_specific": (
        "{who}: discounts are missed more often than elsewhere",
        "This legal entity misses discounts far more often than the rest of the business.",
        "Check payment-run timing and approver coverage for this entity."),
    "reason_code_cluster": (
        "{who}: invoices with the {reason} exception rarely get paid in time",
        "Invoices carrying this exception are mostly paid after the discount has expired.",
        "Treat this exception as time-critical when discount terms apply and route it to the priority queue."),
    "other": ("{who}: recurring missed discounts", "A recurring pattern of missed discounts.",
              "Review these invoices together."),
}
ROUTE_LABEL = {"PO_DISCREPANCY": "PO discrepancy", "NEEDS_CORRECTION": "needs-correction",
               "NONPO_APPROVAL": "non-PO approval", "SUPPLIER_RESOLUTION": "supplier resolution",
               "SUPPLIER_ISSUE": "supplier issue", "DUPLICATE": "duplicate"}
ROUTE_ACTIONS = {
    "PO_DISCREPANCY": "Work purchase-order price and quantity discrepancies first and agree PO updates with Purchasing "
                      "before the window closes.",
    "NEEDS_CORRECTION": "Fix the data issue at the source (supplier template or intake) and correct these invoices first.",
    "NONPO_APPROVAL": "Ask approvers to clear non-PO invoices with discount terms ahead of the rest.",
    "SUPPLIER_RESOLUTION": "Resolve the supplier match as soon as the invoice arrives; the discount clock is running.",
}


# --------------------------------------------------------------------------- facts (all deterministic)
def _days(a: Optional[date], b: Optional[date]) -> Optional[int]:
    return (a - b).days if a and b else None


def build_rows(disc: DiscountService, t: date) -> list[dict]:
    """De-identified outcome rows for the last INSIGHT_WINDOW_DAYS days, newest first (stable order, so cacheable)."""
    start = t - timedelta(days=config.INSIGHT_WINDOW_DAYS)
    done = [r for r in disc.rows() if r["status"] in (CLAIMED, MISSED) and (d := outcome_date(r)) and start <= d <= t]
    done.sort(key=lambda r: (outcome_date(r), r["case_id"]), reverse=True)
    rows = []
    for i, r in enumerate(done[:config.INSIGHT_MAX_ROWS], start=1):
        lag = _days(_date(r["received_at"]), _date(r["invoice_date"]))
        used = None if lag is None else max(0, min(100, round(100 * lag / r["discount_days"])))
        paid, deadline = _date(r["paid_date"]), _date(r["deadline"])
        rows.append({
            "id": f"o{i}", "_case_id": r["case_id"], "_supplier_name": r["supplier_name"],
            "supplier_id": r["supplier_id"], "legal_entity": r["legal_entity"], "currency": r["currency"],
            "terms": f"{Decimal(r['discount_pct']).normalize():f}/{r['discount_days']}",
            "outcome": "claimed" if r["status"] == CLAIMED else "missed",
            "savings": r["savings"], "missed_amount": r["missed_amount"] or "0.00",
            "route": r["route"], "reasons": list(r["reasons"]), "window_used_at_receipt_pct": used,
            "days_in_review": _days(_date(r["submitted_at"]), _date(r["review_entered_at"])),
            "paid_days_after_deadline": _days(paid, deadline) if r["status"] == MISSED and paid else None,
            "never_paid": paid is None})
    return rows


def public(rows: list[dict]) -> list[dict]:
    """The rows as they leave the platform: no local-only (underscore) keys."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


def matches(row: dict, f: dict) -> bool:
    if f.get("supplier_id") and row["supplier_id"] != f["supplier_id"]:
        return False
    if f.get("route") and row["route"] != f["route"]:
        return False
    if f.get("legal_entity") and row["legal_entity"] != f["legal_entity"]:
        return False
    if f.get("reason_code") and f["reason_code"] not in row["reasons"]:
        return False
    if f.get("received_late") == "yes":
        used = row["window_used_at_receipt_pct"]
        if used is None or used < LATE_WINDOW_PCT:
            return False
    return True


def evaluate(rows: list[dict], f: dict) -> dict:
    """The verified numbers behind a pattern: always computed here, never taken from the model."""
    sub = [r for r in rows if matches(r, f)]                   # rows are newest first
    missed = [r for r in sub if r["outcome"] == "missed"]
    streak = 0
    for r in sub:
        if r["outcome"] != "missed":
            break
        streak += 1
    lost: dict[str, Decimal] = {}
    for r in missed:
        lost[r["currency"] or "?"] = lost.get(r["currency"] or "?", Decimal(0)) + Decimal(r["missed_amount"])
    top = lambda key: [k for k, _ in sorted(
        ((k, n) for k, n in _count(missed, key).items()), key=lambda kn: (-kn[1], kn[0]))][:3]
    review = [r["days_in_review"] for r in sub if r["days_in_review"] is not None]
    used = [r["window_used_at_receipt_pct"] for r in sub if r["window_used_at_receipt_pct"] is not None]
    return {"matched": len(sub), "missed_count": len(missed), "claimed_count": len(sub) - len(missed),
            "miss_rate": len(missed) / len(sub) if sub else None, "current_miss_streak": streak,
            "missed": {c: str(money(v)) for c, v in sorted(lost.items())},
            "median_days_in_review": median(review) if review else None,
            "median_window_used_pct": median(used) if used else None,
            "top_routes": top("route"), "top_reasons": top("reasons"),
            "supplier_ids": sorted({r["supplier_id"] for r in sub if r["supplier_id"]}),
            "legal_entities": sorted({r["legal_entity"] for r in sub if r["legal_entity"]}),
            "opportunity_ids": [r["id"] for r in sub], "case_ids": [r["_case_id"] for r in sub][:50]}


def _count(rows: list[dict], key: str) -> dict:
    out: dict = {}
    for r in rows:
        for v in (r[key] if isinstance(r[key], list) else [r[key]]):
            if v:
                out[v] = out.get(v, 0) + 1
    return out


def _is_pattern(m: dict) -> bool:
    return (m["matched"] >= config.INSIGHT_MIN_MATCHES and m["missed_count"] >= 2
            and (m["miss_rate"] or 0) >= config.INSIGHT_MISS_RATE)


def candidates(rows: list[dict]) -> list[dict]:
    """Patterns the rules can see: [{pattern_type, filter, evidence}], most specific cause first, no duplicates."""
    found: list[tuple[str, dict, dict]] = []

    def add(ptype: str, f: dict) -> None:
        m = evaluate(rows, {**dict.fromkeys(FILTER_KEYS, ""), **f})
        if _is_pattern(m):
            found.append((ptype, {**dict.fromkeys(FILTER_KEYS, ""), **f}, m))

    suppliers = sorted({r["supplier_id"] for r in rows if r["supplier_id"]})
    for s in suppliers:
        mine = [r for r in rows if r["supplier_id"] == s]
        late = [r for r in mine if (r["window_used_at_receipt_pct"] or 0) >= LATE_WINDOW_PCT]
        if len(late) >= len(mine) / 2:
            add("late_invoice_arrival", {"supplier_id": s, "received_late": "yes"})
    for route in sorted({r["route"] for r in rows if r["route"] and r["route"] != "AUTO_SUBMIT"}):
        add("review_bottleneck", {"route": route})
        for s in suppliers:
            add("review_bottleneck", {"route": route, "supplier_id": s})
    for code in sorted({c for r in rows for c in r["reasons"]}):
        add("reason_code_cluster", {"reason_code": code})
    for e in sorted({r["legal_entity"] for r in rows if r["legal_entity"]}):
        add("entity_specific", {"legal_entity": e})
        for s in suppliers:
            add("entity_specific", {"legal_entity": e, "supplier_id": s})
    for s in suppliers:
        add("repeated_supplier_miss", {"supplier_id": s})
    return [{"pattern_type": p, "filter": f, "evidence": m} for p, f, m in _dedupe(found)]


def _dedupe(found: list[tuple[str, dict, dict]]) -> list[tuple[str, dict, dict]]:
    """One pattern per set of opportunities: the one that names the cause (PRIORITY), then the narrower filter."""
    best: dict[tuple, tuple] = {}
    for p, f, m in found:
        key = tuple(m["opportunity_ids"])
        rank = (PRIORITY.index(p), -sum(1 for v in f.values() if v))
        if key not in best or rank < best[key][0]:
            best[key] = (rank, (p, f, m))
    out = [v[1] for v in best.values()]
    out.sort(key=lambda x: (-_lost(x[2]), x[0], json.dumps(x[1], sort_keys=True)))
    return out


def _lost(m: dict) -> float:
    return float(sum(Decimal(v) for v in m["missed"].values()))


# --------------------------------------------------------------------------- wording
def _who(rows: list[dict], m: dict, f: dict) -> str:
    names = {r["_supplier_name"] or r["supplier_id"] for r in rows if r["id"] in set(m["opportunity_ids"])}
    if len(names) == 1:
        return next(iter(names))
    return f["legal_entity"] if f.get("legal_entity") and not f.get("supplier_id") else \
        f"{len(names)} suppliers" if names else "Unknown supplier"


def _text(ptype: str, rows: list[dict], f: dict, m: dict) -> dict:
    title, narrative, action = RULE_TEXT.get(ptype, RULE_TEXT["other"])
    route = ROUTE_LABEL.get(f.get("route"), (f.get("route") or "").replace("_", " ").lower())
    action = ROUTE_ACTIONS.get(f.get("route"), action) if ptype == "review_bottleneck" else action
    fill = {"who": _who(rows, m, f), "route": route, "reason": f.get("reason_code", "")}
    return {"title": title.format(**fill), "narrative": narrative, "recommended_action": action}


def _severity(m: dict) -> str:
    return "high" if m["missed_count"] >= 4 and (m["miss_rate"] or 0) >= 0.75 else "medium"


def rules_insights(rows: list[dict]) -> list[dict]:
    out = []
    for i, c in enumerate(candidates(rows)[:config.INSIGHT_MAX_INSIGHTS], start=1):
        out.append({"id": f"i{i}", "source": "rules", "pattern_type": c["pattern_type"], "filter": c["filter"],
                    **_text(c["pattern_type"], rows, c["filter"], c["evidence"]),
                    "severity": _severity(c["evidence"]), "evidence": c["evidence"]})
    return out


# --------------------------------------------------------------------------- the model
def response_schema() -> dict:
    flt = {"type": "object", "additionalProperties": False, "required": FILTER_KEYS,
           "properties": {k: {"type": "string"} for k in FILTER_KEYS}}
    item = {"type": "object", "additionalProperties": False,
            "required": ["pattern_type", "title", "filter", "narrative", "recommended_action", "severity"],
            "properties": {"pattern_type": {"type": "string", "enum": PATTERN_TYPES}, "title": {"type": "string"},
                           "filter": flt, "narrative": {"type": "string"}, "recommended_action": {"type": "string"},
                           "severity": {"type": "string", "enum": SEVERITIES}}}
    return {"type": "object", "additionalProperties": False, "required": ["insights"],
            "properties": {"insights": {"type": "array", "maxItems": config.INSIGHT_MAX_INSIGHTS, "items": item}}}


def _flat(c: dict) -> dict:
    return {"pattern_type": c["pattern_type"], "filter": {k: v for k, v in c["filter"].items() if v},
            "matched": c["evidence"]["matched"], "missed": c["evidence"]["missed_count"]}


class InsightEngine:
    def __init__(self, disc: DiscountService, store: Store, client=None, model: str = config.GROK_MODEL,
                 replay_only: bool = False, cache_dir: Optional[Path] = None, use_llm: Optional[bool] = None):
        self.disc, self.store, self.client, self.model, self.replay_only = disc, store, client, model, replay_only
        self.cache_dir = Path(cache_dir) if cache_dir else Path(os.environ.get("INVOICEFLOW_LLM_CACHE", CACHE_DIR))
        self.use_llm = use_llm
        self.store.conn.executescript(SCHEMA)

    # ---- model call (cached, schema-checked)
    def _cache_path(self, rows: list[dict]) -> Path:
        body = json.dumps(public(rows), sort_keys=True) + "insights" + PROMPT_VERSION + self.model
        return self.cache_dir / f"insights-{hashlib.sha256(body.encode()).hexdigest()[:24]}.json"

    def _call(self, rows: list[dict], cands: list[dict]) -> dict:
        path = self._cache_path(rows)
        if path.exists():
            return json.loads(path.read_text())
        if self.replay_only:
            raise ExtractorUnavailable(f"replay mode: no cached response {path.name}")
        if self.client is None:
            self.client = default_client()
        user = json.dumps({"candidate_patterns": [_flat(c) for c in cands], "rows": public(rows)}, sort_keys=True)
        try:
            resp = self.client.create(
                model=self.model, temperature=0, max_tokens=2500,
                response_format={"type": "json_schema",
                                 "json_schema": {"name": "discount_insights", "strict": True, "schema": response_schema()}},
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
        except (ExtractorUnavailable, ExtractorOutputError):
            raise
        except Exception as e:  # noqa: BLE001 - any transport / SDK failure
            raise ExtractorUnavailable(f"{type(e).__name__}: {e}") from e
        out = parse_response(resp)
        if errs := validate(out, response_schema()):
            raise ExtractorOutputError("schema: " + "; ".join(errs[:3]))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=2))
        return out

    def _ground(self, proposed: list[dict], rows: list[dict]) -> tuple[list[dict], list[str]]:
        """Keep only model patterns that survive verification; numbers are replaced by ours."""
        known = {k: {r[k] for r in rows if r[k]} for k in ("supplier_id", "route", "legal_entity")}
        known["reason_code"] = {c for r in rows for c in r["reasons"]}
        kept, notes, seen = [], [], set()
        for p in proposed:
            label = (p["title"] or p["pattern_type"])[:60]
            f = {k: (p["filter"].get(k) or "").strip() for k in FILTER_KEYS}
            bad = next((k for k in known if f[k] and f[k] not in known[k]), None)
            if f["received_late"] not in ("", "yes"):
                bad = "received_late"
            if bad:
                notes.append(f"dropped '{label}': {bad} {f[bad]!r} is not in the data"); continue
            if not any(f.values()):
                notes.append(f"dropped '{label}': no filter"); continue
            text = " ".join((p["title"], p["narrative"], p["recommended_action"]))
            if re.search(r"[\d%$€£]", text):
                notes.append(f"dropped '{label}': wording contains figures"); continue
            if not (p["title"].strip() and p["narrative"].strip() and p["recommended_action"].strip()):
                notes.append(f"dropped '{label}': empty wording"); continue
            m = evaluate(rows, f)
            if not _is_pattern(m):
                notes.append(f"dropped '{label}': not a pattern in the data ({m['matched']} matched, "
                             f"{m['missed_count']} missed)"); continue
            key = tuple(m["opportunity_ids"])
            if key in seen:
                notes.append(f"dropped '{label}': duplicates another pattern"); continue
            seen.add(key)
            kept.append({"source": "llm", "pattern_type": p["pattern_type"], "filter": f,
                         "title": p["title"].strip()[:140], "narrative": p["narrative"].strip()[:400],
                         "recommended_action": p["recommended_action"].strip()[:300], "severity": p["severity"],
                         "evidence": m})
        kept.sort(key=lambda i: (-_lost(i["evidence"]), i["title"]))
        for n, i in enumerate(kept[:config.INSIGHT_MAX_INSIGHTS], start=1):
            i["id"] = f"i{n}"
        return kept[:config.INSIGHT_MAX_INSIGHTS], notes

    # ---- public
    def week_key(self, t: date) -> str:
        y, w, _ = t.isocalendar()
        return f"{y}-W{w:02d}"

    def generate(self, today_=None, force: bool = False) -> dict:
        """The insights for this ISO week: stored once, regenerated on force. Never raises on a model problem."""
        t = today(today_)
        key = self.week_key(t)
        if not force and (stored := self.get(key)):
            return stored
        self.disc.sync(t)
        rows = build_rows(self.disc, t)
        cands = candidates(rows)
        insights, notes, source = [], [], "rules"
        if self.use_llm is not False and rows:
            try:
                out = self._call(rows, cands)
                insights, dropped = self._ground(out["insights"], rows)
                notes += dropped
                source = "llm" if insights else "rules"
                if not insights:
                    notes.append("no model pattern survived verification; reporting the rule-based patterns")
            except (ExtractorUnavailable, ExtractorOutputError) as e:
                notes.append(f"model unavailable ({type(e).__name__}: {str(e)[:120]}); reporting the rule-based patterns")
        if not insights:
            insights = rules_insights(rows)
        rec = {"week_key": key, "generated_at": utcnow(), "as_of": t.isoformat(), "source": source,
               "model": self.model if source == "llm" else None, "prompt_version": PROMPT_VERSION,
               "rows_considered": len(rows), "insights": insights, "notes": notes}
        with self.store.transaction():
            self.store.conn.execute(
                "INSERT OR REPLACE INTO discount_insights VALUES(?,?,?,?,?,?,?,?,?)",
                (key, rec["generated_at"], rec["as_of"], source, rec["model"], PROMPT_VERSION,
                 json.dumps(insights), json.dumps(notes), len(rows)))
            self.store.event(None, "discount.insights.generated",
                             {"week": key, "source": source, "insights": len(insights), "rows": len(rows)})
        return rec

    def get(self, week_key: str) -> Optional[dict]:
        r = self.store.conn.execute("SELECT * FROM discount_insights WHERE week_key=?", (week_key,)).fetchone()
        if not r:
            return None
        return {"week_key": r["week_key"], "generated_at": r["generated_at"], "as_of": r["as_of"],
                "source": r["source"], "model": r["model"], "prompt_version": r["prompt_version"],
                "rows_considered": r["rows_considered"], "insights": json.loads(r["insights_json"]),
                "notes": json.loads(r["notes_json"])}

    def weeks(self) -> list[str]:
        return [r["week_key"] for r in self.store.conn.execute(
            "SELECT week_key FROM discount_insights ORDER BY week_key DESC").fetchall()]

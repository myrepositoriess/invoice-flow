"""Workflow orchestration: a persisted, resumable state machine per invoice case.

    read_document -> classify -> extract -> normalize -> enrich -> validate -> decide -> submit
                                                                                  |
                                                            AWAITING_REVIEW <-----+
                                                                  | (human action)
                                                      resume at enrich or validate

Properties:
  * every step's output is persisted in step_runs, and the canonical invoice after each step in cases
  * `next_step` is the resume pointer; a human correction moves it back only as far as needed,
    so OCR/LLM extraction is never re-run (and never re-billed) because someone fixed a PO number
  * each step is safe to re-run (pure, or guarded by idempotency keys in submission)
  * a step's bookkeeping (step_runs row, case state + resume pointer, audit event, follow-up job) commits
    in ONE transaction, so state and history can never disagree; the step's own work (OCR, LLM, P2P)
    runs outside any transaction
  * transient failures are retried by the job runner with backoff; the step re-runs, earlier ones do not

In production this maps 1:1 onto Temporal/Step Functions activities; the step functions would not change.
"""
from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import rules
from .config import MAX_JOB_ATTEMPTS
from .db import Store
from .decision import decide
from .documents import DocumentText, classify, read_document
from .enrich import enrich
from .enterprise import EnterpriseSystems
from .models import Invoice
from .normalize import normalize
from .submission import Submitter, TransientError

STEPS = ["read_document", "classify", "extract", "normalize", "enrich", "validate", "decide", "submit"]
COMPONENT_VERSIONS = {"normalize": "1.1.0", "enrich": "1.2.0", "decide": "1.0.0", "submit": "1.0.0",
                      "read_document": "1.0.0", "classify": "1.0.0"}


@dataclass
class StepOutcome:
    next_step: Optional[str]
    state: str
    output: dict = field(default_factory=dict)
    route: Optional[str] = None
    followup: Optional[tuple[str, float]] = None   # (job kind, delay seconds) queued with the state change


class Workflow:
    def __init__(self, store: Store, ent: EnterpriseSystems, extractor, var: Path):
        self.store, self.ent, self.extractor, self.var = store, ent, extractor, var
        self.submitter = Submitter(store, ent)

    # ---------------- driver ----------------
    def process(self, case_id: str) -> str:
        case = self.store.get_case(case_id)
        inv = Invoice(**case["invoice"])
        step = case["next_step"]
        state = case["state"]
        while step:
            component = (f"{self.extractor.name}@{self.extractor.version}" if step == "extract"
                         else f"rules:{rules.ruleset_version()}" if step == "validate"
                         else f"{step}@{COMPONENT_VERSIONS.get(step, '1.0.0')}")
            with self.store.transaction():
                run_id = self.store.start_step(case_id, step, case["generation"], component)
                self.store.update_case(case_id, state="PROCESSING")
            try:
                out: StepOutcome = getattr(self, f"_step_{step}")(case_id, inv)   # no transaction held here
            except TransientError as e:
                with self.store.transaction():
                    self.store.finish_step(run_id, "retryable_error", error=str(e))
                    self.store.event(case_id, "step.transient_error", {"step": step, "error": str(e)})
                raise
            except Exception as e:  # unexpected: park the case, keep the evidence
                with self.store.transaction():
                    self.store.finish_step(run_id, "error", error=traceback.format_exc()[-2000:])
                    self.store.update_case(case_id, state="FAILED", next_step=step, invoice=inv.model_dump())
                    self.store.event(case_id, "step.failed", {"step": step, "error": repr(e)})
                return "FAILED"
            self._complete(case_id, run_id, inv, out, f"step.{step}.completed",
                           {"state": out.state, **_brief(out.output)})
            step, state = out.next_step, out.state
            if out.state in ("AWAITING_REVIEW",):
                break
        return state

    def _complete(self, case_id: str, run_id: int, inv: Invoice, out: StepOutcome, event: str,
                  payload: dict) -> None:
        """Record a finished step atomically: journal row, case state + resume pointer, audit event, follow-up."""
        with self.store.transaction():
            self.store.finish_step(run_id, "ok", out.output)
            self.store.update_case(case_id, state=out.state, next_step=out.next_step,
                                   route=out.route if out.route is not None else inv.route,
                                   invoice=inv.model_dump())
            self.store.event(case_id, event, payload)
            if out.followup:
                kind, delay = out.followup
                self.store.enqueue(case_id, kind, delay_seconds=delay)

    def resume(self, case_id: str, from_step: str, actor: str, reason: str) -> None:
        with self.store.transaction():
            case = self.store.get_case(case_id)
            reused = STEPS[:STEPS.index(from_step)]
            self.store.update_case(case_id, next_step=from_step, generation=case["generation"] + 1,
                                   state="QUEUED")
            self.store.event(case_id, "workflow.resumed", {"from_step": from_step, "reused_steps": reused,
                                                           "reason": reason}, actor=actor, actor_type="human")
            self.store.enqueue(case_id, "process")

    # ---------------- steps ----------------
    def _text_path(self, sha: str) -> Path:
        p = self.var / "text"
        p.mkdir(exist_ok=True)
        return p / f"{sha}.json"

    def _doc(self, inv: Invoice) -> DocumentText:
        return DocumentText.from_dict(json.loads(self._text_path(inv.source["sha256"]).read_text()))

    def _step_read_document(self, case_id: str, inv: Invoice) -> StepOutcome:
        doc = read_document(Path(inv.source["blob_path"]))
        self._text_path(inv.source["sha256"]).write_text(json.dumps(doc.to_dict()))
        inv.source["text_method"] = doc.method
        return StepOutcome("classify", "PROCESSING",
                           {"method": doc.method, "pages": len(doc.pages), "chars": sum(map(len, doc.pages))})

    def _step_classify(self, case_id: str, inv: Invoice) -> StepOutcome:
        kind, reason = classify(self._doc(inv))
        inv.document_type = kind
        if kind == "not_invoice":
            inv.route = "NOT_INVOICE"
            return StepOutcome(None, "NOT_INVOICE", {"document_type": kind, "reason": reason}, route="NOT_INVOICE")
        return StepOutcome("extract", "PROCESSING", {"document_type": kind, "reason": reason})

    def _step_extract(self, case_id: str, inv: Invoice) -> StepOutcome:
        res = self.extractor.extract(self._doc(inv), inv.source)
        inv.fields, inv.lines = res.fields, res.lines
        return StepOutcome("normalize", "PROCESSING", {
            "extractor": f"{res.extractor}@{res.extractor_version}", "fields": sorted(res.fields),
            "line_items": len(res.lines), "warnings": res.warnings,
            "flags": res.flags,     # embedded instructions: reported here, never obeyed
            "min_confidence": min([f.confidence for f in res.fields.values()] or [0])})

    def _step_normalize(self, case_id: str, inv: Invoice) -> StepOutcome:
        return StepOutcome("enrich", "PROCESSING", normalize(inv))

    def _step_enrich(self, case_id: str, inv: Invoice) -> StepOutcome:
        return StepOutcome("validate", "PROCESSING", enrich(inv, self.ent))

    def _step_validate(self, case_id: str, inv: Invoice) -> StepOutcome:
        inv.validation = rules.evaluate(inv, self.ent, case_id)
        inv.ruleset_version = rules.ruleset_version()
        counts: dict[str, int] = {}
        for r in inv.validation:
            counts[r.outcome] = counts.get(r.outcome, 0) + 1
        return StepOutcome("decide", "PROCESSING", {"ruleset": inv.ruleset_version, "outcomes": counts,
                                                    "open_codes": sorted({r.code for r in inv.open_issues()})})

    def _step_decide(self, case_id: str, inv: Invoice) -> StepOutcome:
        touched = any(fv.correction for fv in inv.fields.values()) or any(
            li.field(a).correction for li in inv.lines for a in ("description", "quantity", "unit_price", "amount"))
        route, reasons = decide(inv.validation, human_touched=touched)
        inv.route, inv.route_reasons = route, reasons
        if route in ("AUTO_SUBMIT", "SUBMIT_AFTER_REVIEW"):
            return StepOutcome("submit", "READY_TO_SUBMIT", {"route": route}, route=route)
        if route == "DUPLICATE":
            dup = next(r for r in inv.validation if r.code == "DUPLICATE_INVOICE")
            existing = dup.details.get("existing", {})
            status = self.ent.p2p.get_status(existing["downstream_ref"]) if existing.get("downstream_ref") else None
            out = {"route": route, "existing": existing, "downstream_status": status or "not found in P2P"}
            return StepOutcome(None, "DUPLICATE", out, route=route)
        return StepOutcome("submit", "AWAITING_REVIEW", {"route": route, "reasons": reasons}, route=route)

    def _step_submit(self, case_id: str, inv: Invoice) -> StepOutcome:
        # Belt and braces: never submit unless the latest validation has no open issues.
        if inv.open_issues():
            return StepOutcome("submit", "AWAITING_REVIEW", {"blocked": [r.code for r in inv.open_issues()]})
        res = self.submitter.submit(case_id, inv)
        return self._submit_outcome(case_id, inv, res)

    def reconcile(self, case_id: str) -> str:
        case = self.store.get_case(case_id)
        inv = Invoice(**case["invoice"])
        run_id = self.store.start_step(case_id, "reconcile", case["generation"], "submit@1.0.0")
        res = self.submitter.reconcile(case_id, inv)          # P2P lookup: outside any transaction
        out = self._submit_outcome(case_id, inv, res)
        if out.route is None:
            out.route = inv.route
        self._complete(case_id, run_id, inv, out, "submission.reconciled", out.output)
        return out.state

    def _submit_outcome(self, case_id: str, inv: Invoice, res) -> StepOutcome:
        out = {"result": res.status, "p2p_ref": res.p2p_ref, "detail": res.detail, "via": res.via}
        if res.status == "SUBMITTED":
            inv.source["p2p_ref"] = res.p2p_ref
            return StepOutcome(None, "SUBMITTED", out)
        if res.status == "UNKNOWN":
            # P2P may or may not hold the invoice. No automatic follow-up: the registry claim and outbox row
            # stay held (they block a duplicate), and an AP manager retries via ReviewService.retry_submission,
            # which runs reconcile() (lookup first, create only if missing).
            return StepOutcome(None, "P2P_ERROR", out)
        if res.status == "DUPLICATE":
            inv.route = "DUPLICATE"
            return StepOutcome(None, "DUPLICATE", out, route="DUPLICATE")
        if res.status == "REJECTED":
            inv.route = "DOWNSTREAM_REJECTED"
            return StepOutcome("submit", "AWAITING_REVIEW", out, route="DOWNSTREAM_REJECTED")
        return StepOutcome(None, "MANUAL_RECONCILIATION", out)


def _brief(output: dict) -> dict:
    keep = ("route", "reasons", "result", "p2p_ref", "method", "document_type", "extractor", "flags", "open_codes",
            "supplier_id", "legal_entity", "detail")
    return {k: v for k, v in (output or {}).items() if k in keep}


class Worker:
    """Drains the durable job queue. Run as many as you like; claim_job makes each job run once."""

    def __init__(self, store: Store, workflow: Workflow):
        self.store, self.workflow = store, workflow

    def run_pending(self, ignore_schedule: bool = False, max_rounds: int = 50) -> int:
        n = 0
        for _ in range(max_rounds):
            jobs = self.store.due_jobs(ignore_schedule)
            if not jobs:
                break
            for job in jobs:
                if not self.store.claim_job(job["id"]):
                    continue
                n += 1
                try:
                    if job["kind"] == "process":
                        self.workflow.process(job["case_id"])
                    elif job["kind"] == "reconcile":
                        self.workflow.reconcile(job["case_id"])
                    self.store.finish_job(job["id"], "done")
                except TransientError as e:
                    attempts = job["attempts"] + 1
                    with self.store.transaction():
                        if attempts >= MAX_JOB_ATTEMPTS:
                            self.store.finish_job(job["id"], "dead", str(e))
                            self.store.update_case(job["case_id"], state="FAILED")
                            self.store.event(job["case_id"], "job.dead_lettered",
                                             {"kind": job["kind"], "error": str(e)})
                        else:
                            self.store.retry_job(job["id"], delay_seconds=2 ** attempts, error=str(e))
                            self.store.event(job["case_id"], "job.retry_scheduled",
                                             {"kind": job["kind"], "attempt": attempts, "error": str(e)})
        return n

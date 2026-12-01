"""Composition root: wires the store, enterprise adapters, extractor, workflow and review service.

Swapping an implementation (Postgres store, real SAP adapter, Grok extractor) happens here only.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import ROOT, var_dir
from .db import Store
from .discount_digest import DigestService
from .discount_insights import InsightEngine
from .discounts import DiscountService
from .enterprise import EnterpriseSystems, open_enterprise
from .extraction.heuristic import get_extractor
from .intake import ingest_email
from .notify import NotificationDispatcher, get_notifier
from .review import ReviewService
from .trace import trace_field
from .workflow import Worker, Workflow


@dataclass
class App:
    var: Path
    store: Store
    ent: EnterpriseSystems
    workflow: Workflow
    worker: Worker
    review: ReviewService
    notifications: Optional[NotificationDispatcher] = None
    last_notify: Optional[dict] = None
    discounts: Optional[DiscountService] = None
    insights: Optional[InsightEngine] = None
    digests: Optional[DigestService] = None

    def ingest(self, email: dict) -> dict:
        return ingest_email(self.store, email, self.var)

    def ingest_file(self, path: Path) -> dict:
        return self.ingest(json.loads(Path(path).read_text()))

    def run(self, ignore_schedule: bool = False) -> int:
        n = self.worker.run_pending(ignore_schedule=ignore_schedule)
        if self.notifications:  # side-channel: a notifier failure can never fail a run
            self.last_notify = self.notifications.drain()
        return n

    def trace(self, case_id: str, field: str) -> dict:
        return trace_field(self.store, case_id, field)


def build_app(var: Optional[Path] = None, extractor: Optional[str] = None, reset: bool = False,
              notifier: Optional[str] = None) -> App:
    var = Path(var) if var else var_dir()
    if reset and var.exists():
        shutil.rmtree(var)
    var.mkdir(parents=True, exist_ok=True)
    store = Store(var / "invoiceflow.db")
    ent = open_enterprise(var / "enterprise.db")
    wf = Workflow(store, ent, get_extractor(extractor), var)
    discounts = DiscountService(store, ent)
    insights = InsightEngine(discounts, store)
    return App(var, store, ent, wf, Worker(store, wf), ReviewService(store, ent, wf),
               NotificationDispatcher(store, get_notifier(notifier, var)), discounts=discounts,
               insights=insights,
               digests=DigestService(discounts, insights, store))


def inbox_files() -> list[Path]:
    return sorted((ROOT / "data" / "inbox").glob("*.json"))

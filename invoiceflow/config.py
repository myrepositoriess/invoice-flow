"""Central configuration. Business thresholds live here so they are versioned with the rules."""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ENTERPRISE_DATA = DATA_DIR / "enterprise"


def var_dir() -> Path:
    path = Path(os.environ.get("INVOICEFLOW_VAR", ROOT / "var"))
    path.mkdir(parents=True, exist_ok=True)
    return path


# --- Business thresholds (from the TechGlobal AP policy in the brief) ---
ROUNDING_TOLERANCE = Decimal("1.00")          # invoice-currency units, totals reconciliation
LINE_TOLERANCE = Decimal("0.01")              # qty x unit price vs line amount
PRICE_VARIANCE_TOLERANCE = Decimal("0.02")    # 2% unit-price variance vs PO line
CONFIDENCE_THRESHOLD = 0.85                   # below this a document-derived field needs a human

# --- Extraction ---
# heuristic (offline, deterministic) | grok (live LLM, heuristic fallback) | replay (cached LLM responses)
# grok-only / replay-only: the raw model with no fallback, for measuring the model itself.
EXTRACTOR = os.environ.get("INVOICEFLOW_EXTRACTOR", "heuristic")
# xAI model id; needs XAI_API_KEY (and optionally XAI_BASE_URL) in the environment.
GROK_MODEL = os.environ.get("INVOICEFLOW_GROK_MODEL", "grok-4")

# --- Reliability ---
MAX_JOB_ATTEMPTS = 3
MAX_SUBMIT_ATTEMPTS = 3
RECONCILE_DELAY_SECONDS = 30
P2P_RATE_LIMIT_PER_SECOND = 5.0

# --- Anomaly notifications (invoiceflow/notify.py) ---
# slack | file | console | off. Default: slack if SLACK_WEBHOOK_URL is set, else file (var/notifications.jsonl).
NOTIFIER = os.environ.get("INVOICEFLOW_NOTIFIER")
NOTIFY_MAX_ATTEMPTS = 5
SLACK_TIMEOUT_SECONDS = 5.0
# Logical channels; each can have its own webhook via SLACK_WEBHOOK_URL_<CHANNEL> (e.g. ..._AP_PURCHASING).
NOTIFY_CHANNEL_BY_ROUTE = {
    "NEEDS_CORRECTION": "#ap-review",
    "SUPPLIER_RESOLUTION": "#ap-vendor-master",
    "SUPPLIER_ISSUE": "#ap-vendor-master",
    "PO_DISCREPANCY": "#ap-purchasing",
    "NONPO_APPROVAL": "#ap-approvers",
    "DUPLICATE": "#ap-review",
    "DOWNSTREAM_REJECTED": "#ap-ops",
}
NOTIFY_OPS_CHANNEL = "#ap-ops"
NOTIFY_ENG_CHANNEL = "#invoiceflow-oncall"

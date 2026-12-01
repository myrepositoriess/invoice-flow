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
# P2P_ERROR alerts go where AP managers already work: they are the only role that can retry.
NOTIFY_P2P_ERROR_CHANNEL = NOTIFY_CHANNEL_BY_ROUTE["NONPO_APPROVAL"]   # "#ap-approvers"
NOTIFY_ENG_CHANNEL = "#invoiceflow-oncall"

# --- Early-payment discounts (invoiceflow/discounts.py, discount_insights.py, discount_digest.py) ---
# Which amount the discount percentage applies to: "total" (default) or "subtotal" (before tax and shipping).
# The discounted amount is always total - pct x basis, so a subtotal basis still leaves tax in the amount paid.
DISCOUNT_BASIS = os.environ.get("INVOICEFLOW_DISCOUNT_BASIS", "total")
# "today" for deadlines and digests: INVOICEFLOW_TODAY=YYYY-MM-DD pins it (demos, tests); INVOICEFLOW_TZ picks the zone.
DISCOUNT_TZ = os.environ.get("INVOICEFLOW_TZ")
NOTIFY_DISCOUNT_CHANNEL = "#ap-discounts"          # daily digest to the AP specialists
NOTIFY_AP_MANAGER_CHANNEL = "#ap-managers"         # weekly claimed / missed report to the AP manager
# Base URL of the web UI, used for the deep links in Slack ({UI_BASE_URL}/ui/#early-payment?...).
UI_BASE_URL = os.environ.get("UI_BASE_URL", "http://localhost:8000").rstrip("/")
DISCOUNT_DAILY_HOUR = int(os.environ.get("INVOICEFLOW_DISCOUNT_DAILY_HOUR", "8"))     # local hour of the daily digest
DISCOUNT_WEEKLY_WEEKDAY = int(os.environ.get("INVOICEFLOW_DISCOUNT_WEEKLY_WEEKDAY", "0"))   # 0 = Monday
# Pattern insights: only look at the recent past, never act on a pattern with too few cases behind it.
INSIGHT_WINDOW_DAYS = 90
INSIGHT_MAX_ROWS = 300
INSIGHT_MIN_MATCHES = 3                 # an insight whose filter matches fewer opportunities is dropped
INSIGHT_MISS_RATE = 0.5                 # a supplier / route / entity missing at least this share is a candidate pattern
INSIGHT_MAX_INSIGHTS = 5

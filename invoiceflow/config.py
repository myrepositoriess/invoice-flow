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
# heuristic (offline, deterministic) | claude (live LLM) | replay (cached LLM responses)
EXTRACTOR = os.environ.get("INVOICEFLOW_EXTRACTOR", "heuristic")
CLAUDE_MODEL = os.environ.get("INVOICEFLOW_CLAUDE_MODEL", "claude-sonnet-5-5")

# --- Reliability ---
MAX_JOB_ATTEMPTS = 3
MAX_SUBMIT_ATTEMPTS = 3
RECONCILE_DELAY_SECONDS = 30
P2P_RATE_LIMIT_PER_SECOND = 5.0

"""Primary extractor with a fallback, plus an independent cross-check.

    FallbackExtractor(ClaudeExtractor(), HeuristicExtractor())

* If the primary cannot produce a contract-valid result (no API key, network/HTTP error, refusal, truncated or
  schema-invalid output, replay miss) the fallback's result is used and the reason is recorded in the result's
  warnings, which the extract step writes to the audit trail. The case is never blocked by the model.
* If the primary succeeds, the fallback still runs as a cross-check. Where both extractors read a field and
  disagree, the field's confidence is capped below the review threshold, so the existing LOW_CONFIDENCE rule
  sends it to a human. Agreement of two independent readers is a better trust signal than self-reported certainty.
  Fields only the primary found keep the primary's (quote-verified) confidence.

Nothing here normalizes, looks anything up or decides: the deterministic core is unchanged.
"""
from __future__ import annotations

import re
from collections import Counter

from ..documents import DocumentText
from .base import ExtractionResult

DISAGREEMENT_CONFIDENCE = 0.80          # below config.CONFIDENCE_THRESHOLD (0.85) on purpose


def _same(a, b) -> bool:
    k = lambda s: re.sub(r"[^0-9a-z]", "", str(s).lower())
    return k(a) == k(b)


class FallbackExtractor:
    def __init__(self, primary, fallback, cross_check: bool = True):
        self.primary, self.fallback, self.cross_check = primary, fallback, cross_check
        self.name = f"{primary.name}+{fallback.name}"
        self.version = f"{primary.version}|{fallback.name}@{fallback.version}"
        self.stats: Counter = Counter()

    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult:
        try:
            res = self.primary.extract(doc, source)
        except Exception as e:  # any primary failure degrades to the fallback, never blocks the case
            self.stats["fallback"] += 1
            self.stats[f"fallback:{type(e).__name__}"] += 1
            fb = self.fallback.extract(doc, source)
            fb.warnings.insert(0, f"fallback: {self.primary.name} unavailable ({type(e).__name__}: {e}); "
                                  f"used {fb.extractor}@{fb.extractor_version}")
            return fb
        self.stats["primary"] += 1
        if self.cross_check:
            shadow = self.fallback.extract(doc, source)
            for name, fv in res.fields.items():
                other = shadow.fields.get(name)
                if other is None or other.raw in (None, "") or fv.raw in (None, ""):
                    continue
                if not _same(fv.raw, other.raw):
                    self.stats["disagreements"] += 1
                    fv.confidence = min(fv.confidence, DISAGREEMENT_CONFIDENCE)
                    res.warnings.append(f"{name}: {res.extractor} read {fv.raw!r}, {shadow.extractor} read "
                                        f"{other.raw!r}; confidence capped for review")
        return res

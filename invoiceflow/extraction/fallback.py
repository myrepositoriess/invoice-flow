"""Primary (LLM) extractor with the heuristic as fallback and as an independent cross-check.

    FallbackExtractor(GrokExtractor(), HeuristicExtractor())

Failure: if the primary cannot produce a contract-valid result (no API key, network/HTTP error, refusal, truncated
or schema-invalid output, replay miss) the heuristic's result is used and the reason is recorded in the result's
warnings, which the extract step writes to the audit trail. The case is never blocked by the model.

Success: the heuristic always runs too, and each field is settled by grounding plus agreement. Confidence never
comes from the model's own estimate:

  * the model's value was rejected by the grounding check (not verbatim on or near the cited line, e.g. a "fixed"
    stamped date) or the model gave none -> the heuristic's value and confidence are used; if the heuristic has
    none either the field stays missing and the existing MISSING_FIELD rule applies;
  * grounded and the heuristic reads the same value  -> base confidence for how the text was read
    (never above the heuristic's own confidence);
  * grounded and only the model read it              -> capped at SOLO_CONFIDENCE (still above the review threshold
    for a text layer, so one reader alone is not a reason to stop, but it is not full trust either);
  * grounded but the heuristic read something else   -> the model's value, capped at DISAGREEMENT_CONFIDENCE, below
    the review threshold, so the existing LOW_CONFIDENCE rule sends it to a human.

Line items follow the same logic as a unit: rejected or missing rows are replaced by the heuristic's rows (never
mixed row by row), and rows the heuristic reads differently are capped.

Embedded instructions (TC-34) are flagged here for every document, whichever extractor produced the values, and
any value whose only source is a flagged line is dropped. Nothing here normalizes, looks anything up or decides:
the deterministic core is unchanged.
"""
from __future__ import annotations

import re
from collections import Counter

from ..documents import DocumentText
from . import injection
from .base import ExtractionResult

DISAGREEMENT_CONFIDENCE = 0.80          # below config.CONFIDENCE_THRESHOLD (0.85) on purpose
SOLO_CONFIDENCE = 0.90                  # only the model read it, and it is grounded
LINE_ATTRS = ("description", "quantity", "unit_price", "amount")


def _same(a, b) -> bool:
    k = lambda s: re.sub(r"[^0-9a-z]", "", str(s).lower())
    return k(a) == k(b)


def _blank(fv) -> bool:
    return fv is None or fv.raw in (None, "")


class FallbackExtractor:
    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback
        self.name = f"{primary.name}+{fallback.name}"
        self.version = f"{primary.version}|{fallback.name}@{fallback.version}"
        self.stats: Counter = Counter()

    # ------------------------------------------------------------------ entry point
    def extract(self, doc: DocumentText, source: dict) -> ExtractionResult:
        try:
            res = self.primary.extract(doc, source)
        except Exception as e:  # any primary failure degrades to the fallback, never blocks the case
            self.stats["fallback"] += 1
            self.stats[f"fallback:{type(e).__name__}"] += 1
            fb = self.fallback.extract(doc, source)
            fb.warnings.insert(0, f"fallback: {self.primary.name} unavailable ({type(e).__name__}: {e}); "
                                  f"used {fb.extractor}@{fb.extractor_version}")
            return self._flag_instructions(doc, fb, [])
        self.stats["primary"] += 1
        shadow = self.fallback.extract(doc, source)
        merged = ExtractionResult(
            extractor=res.extractor, extractor_version=res.extractor_version, fields={}, lines=[],
            warnings=list(res.warnings), rejected=res.rejected, lines_rejected=res.lines_rejected, flags=[])
        self._merge_fields(res, shadow, merged)
        self._merge_lines(res, shadow, merged)
        return self._flag_instructions(doc, merged, res.flags)

    # ------------------------------------------------------------------ header fields
    def _merge_fields(self, res: ExtractionResult, shadow: ExtractionResult, out: ExtractionResult) -> None:
        for name in list(dict.fromkeys([*res.fields, *shadow.fields])):
            llm, heur = res.fields.get(name), shadow.fields.get(name)
            if _blank(llm):
                if not _blank(heur):
                    out.fields[name] = heur
                    if name in res.rejected:
                        self.stats["rejected"] += 1
                        out.warnings.append(f"{name}: {res.extractor} value rejected ({res.rejected[name]}); "
                                            f"{shadow.extractor} value {heur.raw!r} used")
                continue
            if _blank(heur):
                llm.confidence = min(llm.confidence, SOLO_CONFIDENCE)
            elif _same(llm.raw, heur.raw):
                llm.confidence = min(llm.confidence, heur.confidence)
            else:
                self.stats["disagreements"] += 1
                llm.confidence = min(llm.confidence, DISAGREEMENT_CONFIDENCE)
                out.warnings.append(f"{name}: {res.extractor} read {llm.raw!r}, {shadow.extractor} read "
                                    f"{heur.raw!r}; confidence capped for review")
            out.fields[name] = llm

    # ------------------------------------------------------------------ line items
    def _merge_lines(self, res: ExtractionResult, shadow: ExtractionResult, out: ExtractionResult) -> None:
        if res.lines_rejected or not res.lines:
            if shadow.lines:
                self.stats["lines_from_fallback"] += 1
                out.warnings.append(f"line items: {shadow.extractor} rows used"
                                    + (f" ({res.extractor} rows rejected)" if res.lines_rejected else ""))
            out.lines = shadow.lines
            return
        out.lines = res.lines
        same_shape = len(res.lines) == len(shadow.lines)
        if shadow.lines and not same_shape:
            out.warnings.append(f"line items: {res.extractor} read {len(res.lines)} rows, {shadow.extractor} read "
                                f"{len(shadow.lines)}; confidence capped for review")
        for i, li in enumerate(res.lines):
            other = shadow.lines[i] if same_shape and shadow.lines else None
            for attr in LINE_ATTRS:
                fv = li.field(attr)
                if _blank(fv):
                    continue
                if not shadow.lines:
                    fv.confidence = min(fv.confidence, SOLO_CONFIDENCE)
                elif other is None or not _same(fv.raw, other.field(attr).raw):
                    self.stats["disagreements"] += 1
                    fv.confidence = min(fv.confidence, DISAGREEMENT_CONFIDENCE)
                    if other is not None:
                        out.warnings.append(f"lines[{li.index}].{attr}: {res.extractor} read {fv.raw!r}, "
                                            f"{shadow.extractor} read {other.field(attr).raw!r}; "
                                            f"confidence capped for review")
                else:
                    fv.confidence = min(fv.confidence, other.field(attr).confidence)

    # ------------------------------------------------------------------ embedded instructions
    def _flag_instructions(self, doc: DocumentText, res: ExtractionResult, model_flags: list[str]) -> ExtractionResult:
        local = injection.scan(doc)
        flags = list(dict.fromkeys([*local, *model_flags]))
        if not flags:
            return res
        self.stats["instructions_flagged"] += 1
        blocked = {" ".join(x.split()) for x in local}
        # values read from an instruction line are dropped (the heuristic can read any line; the model path is
        # already blocked in ground())
        for name in [n for n, fv in res.fields.items()
                     if fv.evidence and " ".join(fv.evidence.snippet.split()) in blocked]:
            res.warnings.append(f"{name}: value dropped, its only source line is an embedded instruction")
            del res.fields[name]
        res.flags = flags
        if not any("instructions addressed to automated systems" in w for w in res.warnings):
            res.warnings.append(injection.flag_message(flags))
        return res

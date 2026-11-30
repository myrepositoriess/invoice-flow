"""Mailbox intake.

In production a mail connector (Graph API / Gmail push) delivers message events at-least-once.
This module makes intake idempotent at two levels before any expensive work happens:
  * event level:    the same Message-ID is processed once
  * document level: the same file bytes (sha256) create one case, however many emails carry them
Business-level duplicates (same invoice, different file) are caught later by the registry key.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from .config import ROOT
from .db import Store
from .models import Invoice

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}


def ingest_email(store: Store, email: dict, var: Path) -> dict:
    """Ingest one mailbox event atomically.

    The message-id record, the attachment hashes, the new cases, their audit events and their queued jobs
    commit together. A crash part-way leaves nothing behind, so the at-least-once redelivery processes the
    email again from scratch instead of finding a hash that points to a case that was never created.
    Blob files may be written before a rollback; they are content-addressed, so a retry reuses them.
    """
    with store.transaction():
        return _ingest_email(store, email, var)


def _ingest_email(store: Store, email: dict, var: Path) -> dict:
    mid = email["message_id"]
    if not store.record_email(mid, email.get("received_at", ""), email.get("from", ""), email.get("subject", ""),
                              email.get("body", "")):
        store.event(None, "intake.duplicate_event_ignored", {"message_id": mid})
        return {"message_id": mid, "status": "duplicate_event_ignored", "cases": []}

    atts = email.get("attachments", [])
    if not atts:
        store.event(None, "intake.correspondence_archived", {"message_id": mid, "subject": email.get("subject")})
        return {"message_id": mid, "status": "no_attachments_correspondence", "cases": []}

    blobs = var / "blobs"
    blobs.mkdir(exist_ok=True)
    created, skipped = [], []
    for att in atts:
        src = Path(att["path"])
        src = src if src.is_absolute() else ROOT / src
        data = src.read_bytes()
        suffix = src.suffix.lower()
        if suffix not in ALLOWED_SUFFIXES or len(data) > MAX_ATTACHMENT_BYTES:
            store.event(None, "intake.attachment_rejected", {"message_id": mid, "filename": att["filename"],
                                                             "reason": "type or size not allowed"})
            skipped.append(att["filename"])
            continue
        sha = hashlib.sha256(data).hexdigest()
        if (existing := store.get_attachment(sha)) is not None:
            store.event(existing["case_id"], "intake.duplicate_attachment_linked",
                        {"message_id": mid, "filename": att["filename"], "sha256": sha})
            skipped.append(att["filename"])
            continue
        blob_path = blobs / f"{sha}{suffix}"
        shutil.copyfile(src, blob_path)           # immutable original, content-addressed
        case_id = store.next_case_id()
        inv = Invoice(case_id=case_id, source={"message_id": mid, "filename": att["filename"], "sha256": sha,
                                               "blob_path": str(blob_path), "sender": email.get("from"),
                                               "received_at": email.get("received_at")})
        if not store.record_attachment(sha, att["filename"], str(blob_path), mid, case_id):
            continue  # lost a race with another intake worker; theirs wins
        store.create_case(case_id, mid, sha, att["filename"], inv.model_dump())
        store.event(case_id, "intake.case_created", {"message_id": mid, "filename": att["filename"], "sha256": sha})
        store.enqueue(case_id, "process")
        created.append(case_id)
    return {"message_id": mid, "status": "accepted", "cases": created, "skipped": skipped}

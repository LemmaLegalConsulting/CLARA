"""Find a literal phrase in the current matter's locally available evidence."""

import re

from apps.matters.document_context import get_case_documents_with_status, local_source_text
from apps.matters.work_product import evidence_only

MAX_DOCUMENTS = 60
MAX_CHARACTERS = 80_000
MAX_HITS = 8
CONTEXT = 100

# Preserve the date field's meaning, including when a record only gives its update time.
DATE_FIELDS = (
    ("date", "Record date"),
    ("date_posted", "Posted"),
    ("created_at", "Created"),
    ("updated_at", "Updated"),
)


def find_evidence(matter, phrase):
    phrase = phrase.strip()
    if not 2 <= len(phrase) <= 160 or not phrase.isprintable():
        raise ValueError("After /find, enter a phrase of 2 to 160 printable characters.")
    pattern = re.compile(r"\s+".join(re.escape(word) for word in phrase.split()), re.IGNORECASE)
    documents, _ = get_case_documents_with_status(matter, include_remote=False)
    eligible = [doc for doc in evidence_only(documents) if not doc.get("isWebhookDocumentNotice")]
    # Use source order, the same order as the case materials screen. Keep at most
    # one excerpt per matching record so a repetitive note cannot fill the list.
    hits = []
    matched = searched = truncated = unavailable = remote_only = 0
    for doc in eligible[:MAX_DOCUMENTS]:
        original = local_source_text(doc)
        if not original:
            if doc.get("hasFile"):
                remote_only += 1
            else:
                unavailable += 1
            continue
        searched += 1
        truncated += len(original) > MAX_CHARACTERS
        searchable = original[:MAX_CHARACTERS]
        match = pattern.search(searchable)
        if match is None:
            continue
        matched += 1
        if len(hits) >= MAX_HITS:
            continue
        start = max(0, match.start() - CONTEXT)
        end = min(len(searchable), match.end() + CONTEXT)
        raw = doc.get("raw") or {}
        date = next(
            (
                f"{label}: {raw[key][:50]}"
                for key, label in DATE_FIELDS
                if isinstance(raw.get(key), str) and raw[key].strip()
            ),
            "",
        )
        hits.append(
            {
                "documentId": doc["id"],
                "title": doc["title"][:300],
                "kind": doc["kind"],
                "dateLabel": date,
                "before": original[start : match.start()],
                "match": match.group(),
                "after": original[match.end() : end],
                "startCharacter": match.start() + 1,
                "endCharacter": match.end(),
            }
        )
    return {
        "hits": hits,
        "matched": matched,
        "searched": searched,
        "truncated": truncated,
        "unavailable": unavailable,
        "remoteOnly": remote_only,
        "overLimit": max(0, len(eligible) - MAX_DOCUMENTS),
    }

"""Append an advocate-selected, source-backed excerpt to an existing drafting selection."""

import hashlib
import json
from pathlib import PureWindowsPath

from django.core import signing
from django.utils import timezone

from apps.matters.document_context import get_case_documents_with_status, local_source_text
from apps.matters.work_product import evidence_only
from apps.sources.passages import research_passage


class ExcerptChanged(ValueError):
    pass


def checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _selection_digest(entry):
    fields = (
        "id",
        "title",
        "citation",
        "category",
        "source",
        "text",
        "sourceExcerpt",
        "sourceDocumentId",
        "purpose",
        "sourceKind",
        "snippet",
    )
    data = {key: entry[key] for key in fields if key in entry}
    data["metadata"] = {k: v for k, v in entry["metadata"].items() if k != "attestation"}
    return checksum(json.dumps(data, sort_keys=True, separators=(",", ":")))


def attest_selection(entry):
    entry["metadata"]["attestation"] = signing.Signer(salt="drafting.review-excerpt").sign(
        _selection_digest(entry)
    )
    return entry


def selection_is_intact(entry):
    meta = entry.get("metadata")
    if not isinstance(meta, dict) or not isinstance(meta.get("attestation"), str):
        return False
    try:
        return signing.Signer(salt="drafting.review-excerpt").unsign(
            meta["attestation"]
        ) == _selection_digest(entry)
    except signing.BadSignature:
        return False


def facts_for_drafting(entries, matter_id):
    """Keep edits to a selected excerpt, with the attribution appropriate to its current text."""
    facts = []
    for fact in entries or []:
        if not isinstance(fact, dict):
            continue
        meta = fact.get("metadata") or {}
        if str(fact.get("id", "")).startswith("review-excerpt:") and (
            not selection_is_intact(fact) or meta.get("matterId") != matter_id
        ):
            facts.append(
                {
                    "id": fact["id"],
                    "title": fact.get("title", ""),
                    "category": "attorney_note",
                    "text": fact.get("text", ""),
                    "citation": "Attorney-edited drafting material",
                }
            )
        else:
            facts.append(fact)
    return facts


def logical_source_path(path):
    if not isinstance(path, str) or not path:
        return ""
    parsed = PureWindowsPath(path)
    return path if not parsed.anchor and ".." not in parsed.parts and ":" not in path else ""


def source_locator(meta):
    """Only original-source fields belong in shared document history."""
    if not isinstance(meta, dict):
        return {}
    fields = (
        "sourceChecksum",
        "jurisdiction",
        "court",
        "decisionDate",
        "authorityLevel",
        "treatmentStatus",
        "supersededOrCriticized",
        "openedAt",
        "textBasis",
        "originalSourceKey",
        "textChecksum",
        "excerptChecksum",
        "startWord",
        "endWord",
        "pages",
        "sourceSha256",
        "sourcePath",
        "sourceSystemId",
        "sourceModifiedAt",
        "documentVersion",
        "chunkOrdinal",
        "effectiveDate",
        "selectedAt",
        "selectedBy",
    )
    locator = {key: meta[key] for key in fields if key in meta}
    if "sourcePath" in locator:
        locator["sourcePath"] = logical_source_path(locator["sourcePath"])
    target = meta.get("open")
    if isinstance(target, dict):
        locator["open"] = {
            key: target[key]
            for key in (
                "kind",
                "sourceId",
                "versionId",
                "decisionId",
                "ocrChunkId",
                "documentSlug",
                "chunkId",
            )
            if key in target
        }
    return locator


def excerpt_locator(entry):
    meta = entry.get("metadata") or {}
    return (
        source_locator(meta)
        if isinstance(meta, dict) and meta.get("excerptFormat") == "word-window-v1"
        else {}
    )


def excerpt_key(passage):
    identity = [
        passage["discoveredFrom"],
        passage["sourceKind"],
        passage["role"],
        passage["sourceKey"],
        passage["textChecksum"],
        passage["startWord"],
        passage["endWord"],
        passage["excerptChecksum"],
        passage.get("pages", []),
        passage.get("open", {}),
    ]
    return "review-excerpt:" + checksum(json.dumps(identity, separators=(",", ":"), sort_keys=True))


def _matches_words(original, locator, excerpt):
    start, end = locator.get("startWord"), locator.get("endWord")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        return False
    words = original.split()
    return end <= len(words) and " ".join(words[start - 1 : end]) == excerpt


def _library_text(source):
    meta = source["metadata"]
    hit = {"id": meta["originalSourceKey"], "open": meta["open"], "metadata": meta}
    if meta["open"]["kind"] == "caselaw":
        from apps.caselaw.models import CaseLawDecision

        decision = CaseLawDecision.objects.filter(
            pk=meta["open"]["decisionId"], approved_for_search=True, approved_for_drafting=True
        ).first()
        if (
            not decision
            or (meta.get("sourceSha256") and meta["sourceSha256"] != decision.source_sha256)
            or meta.get("treatmentStatus") != decision.treatment_status
            or meta.get("supersededOrCriticized")
            != bool(
                decision.negative_treatment_type
                or decision.vacated_date
                or decision.reversed_date
                or decision.overruled_by
            )
        ):
            raise ExcerptChanged(
                "The decision's treatment or drafting approval changed. Review it in the library."
            )
    text, pages, _ = research_passage(hit, source["snippet"])
    if (
        not text
        or checksum(text) != meta["textChecksum"]
        or pages != meta["pages"]
        or checksum(source["snippet"]) != meta["excerptChecksum"]
        or not _matches_words(text, meta, source["snippet"])
    ):
        raise ExcerptChanged("The library source changed or is no longer available. Review its current text.")


def check_selected_libraries(sources):
    for source in sources or []:
        if isinstance(source, dict) and str(source.get("id", "")).startswith("review-excerpt:"):
            try:
                if not selection_is_intact(source):
                    raise ExcerptChanged(
                        "The selected library excerpt or attribution changed. Select it again."
                    )
                _library_text(source)
            except ExcerptChanged:
                raise
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise ExcerptChanged(
                    "A selected library excerpt is unavailable or changed. Review the drafting sources."
                ) from exc


def _check_case_text(matter, passage, *, documents=None):
    # The source must still be identifiable in this matter's locally available record.
    # A remote-only download has no local original to compare on this short request.
    if documents is None:
        documents, _ = get_case_documents_with_status(matter, include_remote=False)
    doc = next(
        (
            doc
            for doc in evidence_only(documents)
            if doc["id"] == passage["documentId"] and not doc.get("isWebhookDocumentNotice")
        ),
        None,
    )
    if doc is None or doc["kind"] != passage["sourceKind"]:
        raise ExcerptChanged("The case source is unavailable. Reopen it in the case file.")
    raw = doc.get("raw") or {}
    if doc["kind"] != "case_note" and not any(
        isinstance(raw.get(k), str) and raw[k].strip() for k in ("body", "text", "content")
    ):
        raise ExcerptChanged(
            "The original is available only through a download. Select it in Drafting's fact review."
        )
    text = local_source_text(doc)
    if (
        not text
        or checksum(text) != passage["textChecksum"]
        or not _matches_words(text, passage, passage["text"])
    ):
        raise ExcerptChanged("The case source changed. Review the current excerpt.")


def check_case_excerpts(matter, facts):
    documents = None
    for fact in facts:
        meta = fact.get("metadata") or {}
        if (
            not str(fact.get("id", "")).startswith("review-excerpt:")
            or not isinstance(meta, dict)
            or meta.get("excerptFormat") != "word-window-v1"
        ):
            continue
        if documents is None:
            documents, _ = get_case_documents_with_status(matter, include_remote=False)
        _check_case_text(
            matter,
            {
                **meta,
                "documentId": fact.get("sourceDocumentId"),
                "text": fact["text"],
                "sourceKind": "case_note" if fact["category"] == "case_note" else "case_document",
            },
            documents=documents,
        )


def check_selected_materials(session):
    check_selected_libraries(session.selected_source_results)
    check_case_excerpts(session.matter, facts_for_drafting(session.selected_curated_facts, session.matter_id))


def selection_for(passage, user, matter):
    key = excerpt_key(passage)
    metadata = {
        **passage["provenance"],
        "originalSourceKey": passage["sourceKey"],
        "textChecksum": passage["textChecksum"],
        "excerptChecksum": passage["excerptChecksum"],
        "startWord": passage["startWord"],
        "endWord": passage["endWord"],
        "pages": passage.get("pages", []),
        "selectedBy": user.pk,
        "selectedAt": timezone.now().isoformat(),
        "excerptFormat": "word-window-v1",
    }
    common = {"id": key, "title": passage["title"], "citation": passage["citation"], "metadata": metadata}
    if checksum(passage["text"]) != passage["excerptChecksum"]:
        raise ExcerptChanged("The saved excerpt could not be verified. Start a fresh review.")
    if passage["discoveredFrom"] == "library":
        metadata["open"] = passage["open"]
        source = {
            **common,
            "sourceKind": passage["sourceKind"],
            "purpose": passage["role"],
            "snippet": passage["text"],
        }
        attest_selection(source)
        check_selected_libraries([source])
        return "selected_source_results", source
    _check_case_text(matter, passage)
    metadata["matterId"] = matter.pk
    return "selected_curated_facts", attest_selection(
        {
            **common,
            "category": "case_note" if passage["sourceKind"] == "case_note" else "document_excerpt",
            "source": passage["kind"],
            "text": passage["text"],
            "sourceExcerpt": passage["text"],
            "sourceDocumentId": passage["documentId"],
        }
    )

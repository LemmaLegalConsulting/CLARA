"""Resolve material from the local research libraries to its readable source text."""

from django.db import models

from apps.caselaw.models import CaseLawSearchDocument
from apps.sources.library import load_manifest, manifest_paths
from apps.sources.models import ManagedSourceChunk


def source_text(path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    marker = "## Source text"
    return text.split(marker, 1)[-1].strip() if marker in text else text.strip()


def content_chunk(document_slug, chunk_id):
    for manifest_path in manifest_paths():
        manifest = load_manifest(manifest_path)
        if not manifest:
            continue
        if manifest.get("document_slug") != document_slug:
            continue
        for item in manifest.get("chunks", []):
            item_id = str(item.get("id"))
            requested_id = str(chunk_id)
            if item_id != requested_id and item_id != requested_id.lstrip("0"):
                continue
            chunk_path = manifest_path.parent / item["file"]
            if not chunk_path.is_file():
                continue
            return manifest_path, manifest, item, chunk_path
    return None


def managed_chunk(source_id, ordinal):
    return (
        ManagedSourceChunk.objects.filter(
            version__source_id=source_id,
            ordinal=ordinal,
            version__source__state="published",
            version__source__current_version_id=models.F("version_id"),
        )
        .select_related("version", "version__source")
        .first()
    )


def research_passage(hit, query):
    """Return source text, current pages and the exact target that produced the text."""
    target = hit["open"]
    kind = target.get("kind")
    if kind == "content":
        resolved = content_chunk(target["documentSlug"], target["chunkId"])
        if resolved:
            return source_text(resolved[3]), list(resolved[2].get("pages") or []), target
    elif kind == "managed":
        chunk = managed_chunk(target["sourceId"], hit["metadata"]["chunkOrdinal"])
        if chunk and chunk.version_id == target["versionId"]:
            pages = [page for page in (chunk.page_start, chunk.page_end) if page]
            return chunk.text, pages, {**target, "pages": pages}
    elif kind == "caselaw":
        from apps.matters.document_context import search_chunks

        documents = CaseLawSearchDocument.objects.filter(
            decision_id=target["decisionId"],
            decision__approved_for_search=True,
            document_type="ocr_chunk",
            chunk__decision_id=target["decisionId"],
        ).select_related("chunk")
        if "ocrChunkId" in target:
            pinned = documents.filter(chunk_id=target["ocrChunkId"]).first()
            if not pinned:
                return "", [], {}
            chunk = pinned.chunk
            return (
                chunk.text,
                list(dict.fromkeys(page for page in (chunk.page_start, chunk.page_end) if page is not None)),
                target,
            )
        document_id = hit["id"].rsplit(":", 1)[-1]
        match = documents.filter(pk=document_id).first() if document_id.isdecimal() else None
        if not match:
            # Search only original OCR, never the model-written index summaries.
            chunks = [
                {"index": doc.chunk.ordinal, "text": doc.chunk.text, "chunk": doc.chunk} for doc in documents
            ]
            hits = search_chunks(chunks, query, limit=1)
            if not hits:
                return "", [], {}
            chunk = hits[0]["chunk"]
        else:
            chunk = match.chunk
        return (
            chunk.text,
            list(dict.fromkeys(page for page in (chunk.page_start, chunk.page_end) if page is not None)),
            {**target, "ocrChunkId": chunk.pk},
        )
    return "", [], {}

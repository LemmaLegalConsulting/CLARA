"""Bounded paragraph support lookup. Each result references an excerpt the server opened."""

import hashlib
import json
import logging
import re

from django.conf import settings
from django.utils import timezone

from apps.ai import review_library
from apps.ai.models import ParagraphReview
from apps.ai.openai_client import OpenAIBackendError, OpenAICompatibleClient, parse_json_reply
from apps.ai.prompt_catalog import render_prompt
from apps.drafting.review_excerpts import (
    ExcerptChanged,
    check_selected_libraries,
    check_case_excerpts,
    excerpt_locator,
    logical_source_path,
    facts_for_drafting,
)
from apps.drafting.source_bindings import STYLE_ONLY_ROLES, classify_source_result, selected_matter_facts
from apps.matters.document_context import (
    chunk_text,
    get_case_documents_with_status,
    get_document_text,
    search_chunks,
)
from apps.matters.work_product import evidence_only
from apps.sources.models import SourceConfiguration
from apps.sources.passages import research_passage

logger = logging.getLogger(__name__)

MAX_CALLS = 6
MAX_MATERIALS = 80
MAX_TEXT = 120000


def _function(name, description, *arguments):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {arg: {"type": "string"} for arg in arguments},
                "required": list(arguments),
                "additionalProperties": False,
            },
            "strict": True,
        },
    }


TOOLS = [
    _function("search_materials", "Find candidate materials in this review's inventory.", "query"),
    _function("open_passage", "Read a passage from a material in this review's inventory.", "id", "query"),
]


class ReviewTools:
    def __init__(self, draft, scope, progress, *, library_query=""):
        self.items = {}
        self.passages = []
        self.calls = []
        self.gaps = []
        self.progress = progress
        self.library_query = library_query
        self.jurisdiction = draft.session.matter.jurisdiction
        self.library_report = None
        self.selection_changed = False
        session = draft.session
        matter = session.matter
        for fact in selected_matter_facts(session):
            self.add(
                fact.title,
                "Selected fact",
                fact.text,
                citation=fact.source_label,
                source_key=f"fact:{fact.pk}",
            )
        facts = facts_for_drafting(session.selected_curated_facts, matter.pk)
        try:
            check_case_excerpts(matter, facts)
        except ExcerptChanged as exc:
            self.selection_changed = True
            self.gaps.append(str(exc))
            facts = [fact for fact in facts if not str(fact.get("id", "")).startswith("review-excerpt:")]
        for fact in facts:
            if isinstance(fact, dict):
                self.add(
                    fact.get("title"),
                    (
                        "Edited drafting selection"
                        if fact.get("citation") == "Attorney-edited drafting material"
                        else "Selected " + str(fact.get("category") or "fact").replace("_", " ")
                    ),
                    fact.get("text"),
                    citation=fact.get("citation") or fact.get("source"),
                    source_key=fact.get("id"),
                    document_id=fact.get("sourceDocumentId"),
                    provenance=fact.get("metadata") or {},
                )
        for source in session.selected_source_results or []:
            if isinstance(source, dict):
                try:
                    check_selected_libraries([source])
                except ExcerptChanged as exc:
                    self.selection_changed = True
                    self.gaps.append(
                        f'{source.get("title") or "Selected source"}: {exc} Reselect or remove it before requesting wording.'
                    )
                    continue
                self.add(
                    source.get("title"),
                    str(source.get("purpose") or "Selected reference").replace("_", " "),
                    source.get("snippet"),
                    citation=source.get("citation"),
                    source_key=source.get("id") or source.get("citation"),
                    role=classify_source_result(source)[0],
                    source_kind=source.get("sourceKind") or "selected_source",
                    provenance=source.get("metadata") or {},
                )
        if scope == "case_file":
            documents, problem = get_case_documents_with_status(matter)
            if problem:
                self.gaps.append("The case-file inventory may be incomplete.")
            materials = [doc for doc in evidence_only(documents) if not doc.get("isWebhookDocumentNotice")]
            unopened = sum(1 for doc in materials if doc["kind"] == "case_document" and not doc.get("text"))
            if unopened:
                self.gaps.append(
                    f"{unopened} case document(s) were indexed by title or description. Only opened passages were read."
                )
            for doc in materials:
                if not doc.get("isWebhookDocumentNotice"):
                    self.add(
                        doc["title"],
                        doc["kind"].replace("_", " "),
                        "",
                        citation=doc["citation"],
                        document=doc,
                        source_key=doc["id"],
                        document_id=doc["id"],
                        source_kind=doc["kind"],
                        provenance={
                            "sourceSystemId": doc.get("remoteId") or "",
                            "sourceModifiedAt": (doc.get("raw") or {}).get("updated_at") or "",
                        },
                    )

    def add(
        self,
        title,
        kind,
        text,
        *,
        citation="",
        document=None,
        source_key=None,
        document_id=None,
        role="record_evidence",
        source_kind="selected_fact",
        provenance=None,
        library_hit=None,
    ):
        if len(self.items) >= MAX_MATERIALS and not library_hit:
            gap = f"Only the first {MAX_MATERIALS} available materials were indexed."
            if gap not in self.gaps:
                self.gaps.append(gap)
            return
        if (
            isinstance(provenance, dict)
            and provenance.get("excerptFormat") == "word-window-v1"
            and hashlib.sha256(str(text or "").encode("utf-8", errors="replace")).hexdigest()
            != provenance.get("excerptChecksum")
        ):
            kind = "Edited drafting selection"
            citation, document_id, provenance = "Attorney-edited drafting material", None, {}
            source_key = (
                "edited:" + hashlib.sha256(str(text or "").encode("utf-8", errors="replace")).hexdigest()
            )
        key = f"S{len(self.items) + 1}"
        self.items[key] = {
            "id": key,
            "title": str(title or "Untitled material")[:400],
            "kind": kind,
            "citation": str(citation or "")[:500],
            "text": str(text or ""),
            "document": document,
            "libraryHit": library_hit,
            "sourceKey": str(source_key or ""),
            "documentId": str(document_id or ""),
            "role": role,
            "sourceKind": source_kind,
            "provenance": {
                k: provenance[k]
                for k in (
                    "jurisdiction",
                    "sourceSha256",
                    "sourceChecksum",
                    "effectiveDate",
                    "documentVersion",
                    "pdfPages",
                    "textBasis",
                    "treatmentStatus",
                    "supersededOrCriticized",
                    "court",
                    "decisionDate",
                    "authorityLevel",
                    "managedSourceVersionId",
                    "chunkOrdinal",
                    "originalSourceKey",
                    "sourcePath",
                    "sourceSystemId",
                    "sourceModifiedAt",
                    "openedAt",
                    "selectedAt",
                    "selectedBy",
                    "excerptFormat",
                )
                if isinstance(provenance, dict) and k in provenance
            },
        }

        if "sourcePath" in self.items[key]["provenance"]:
            self.items[key]["provenance"]["sourcePath"] = logical_source_path(provenance["sourcePath"])
        if isinstance(provenance, dict) and provenance.get("excerptFormat") == "word-window-v1":
            self.items[key]["provenance"]["selectedExcerpt"] = excerpt_locator({"metadata": provenance})

    def lookup_library(self):
        if self.library_report is None:
            self.progress("Searching the local law library")
            hits, self.library_report = review_library.lookup(self.library_query, self.jurisdiction)
            self.gaps.extend(self.library_report["gaps"])
            for hit in hits:
                meta = hit["metadata"]
                self.add(
                    hit["title"],
                    hit["corpusLabel"],
                    "",
                    citation=hit["citation"],
                    source_key=hit["id"],
                    role="background_reference" if hit["corpus"] == "treatises" else "legal_authority",
                    source_kind=hit["corpus"],
                    provenance=meta,
                    library_hit=hit,
                )
                if meta.get("warning"):
                    self.gaps.append(f'{hit["title"]}: {meta["warning"]}')
                if meta.get("supersededOrCriticized"):
                    self.gaps.append(
                        f'{hit["title"]}: negative treatment is recorded. Check the original and its history.'
                    )
        matches = [item["id"] for item in self.items.values() if item["libraryHit"]]
        return {"ids": matches, **self.library_report}

    def inventory(self):
        return [{k: item[k] for k in ("id", "title", "kind")} for item in self.items.values()]

    def schemas(self):
        if self.library_query:
            return [
                *TOOLS,
                _function("search_library", "Return the results of the approved local law query."),
            ]
        return TOOLS

    def run(self, name, arguments):
        definitions = {schema["function"]["name"]: schema["function"] for schema in self.schemas()}
        definition = definitions.get(name) if isinstance(name, str) else None
        if (
            not definition
            or not isinstance(arguments, dict)
            or set(arguments) != set(definition["parameters"]["required"])
        ):
            result = {"error": "Unknown tool or invalid arguments."}
        elif any(
            not isinstance(value, str) or not value.strip() or len(value) > 2000
            for value in arguments.values()
        ):
            result = {"error": "Supply a short text value for every argument."}
        else:
            actions = {
                "search_materials": self.search_materials,
                "open_passage": self.open_passage,
                "search_library": self.lookup_library,
            }
            result = actions[name](**arguments)
        trace_args = arguments if isinstance(arguments, dict) and "error" not in result else {}
        self.calls.append(
            {
                "tool": name if definition else "unavailable tool",
                "arguments": trace_args,
                "result": result.get("id") or result.get("ids") or result,
            }
        )
        return result

    def search_materials(self, query):
        self.progress("Searching available material")
        terms = set(re.findall(r"\w{3,}", query.casefold())) - {
            "the",
            "and",
            "for",
            "was",
            "that",
            "this",
            "with",
        }
        scored = []
        for item in self.items.values():
            doc = item["document"] or {}
            preview = item["text"][:MAX_TEXT] or doc.get("text", "")[:MAX_TEXT] or doc.get("snippet", "")
            words = set(re.findall(r"\w+", (item["title"] + " " + preview).casefold()))
            score = len(terms & words)
            if score:
                scored.append((score, item["id"]))
        scored.sort(key=lambda hit: -hit[0])
        return {"ids": [key for _, key in scored[:8]], "matches": len(scored)}

    def open_passage(self, id, query):
        item = self.items.get(id)
        if item is None:
            return {"error": "That material is outside this review."}
        self.progress("Reading a source passage")
        doc = item["document"]
        pages = []
        hit = item["libraryHit"]
        if hit:
            text, pages, target = research_passage(hit, query)
        elif doc:
            if "openedText" not in item:
                item["openedText"] = get_document_text(doc, allow_metadata_fallback=False)
            text = item["openedText"]
        else:
            text = item["text"]
        if re.search(r"[\x00\ud800-\udfff]", text):
            self.gaps.append(f"The extracted text for {item['title']} contains unreadable characters.")
            return {"error": self.gaps[-1]}
        if not text[:MAX_TEXT].strip():
            self.gaps.append(f"No readable source text for {item['title']}.")
            return {"error": self.gaps[-1]}
        if len(text) > MAX_TEXT:
            self.gaps.append(f"Only the first {MAX_TEXT:,} characters of {item['title']} were searched.")
        chunks = chunk_text(text[:MAX_TEXT], words_per_chunk=95, overlap=20)
        hits = search_chunks(chunks, query, limit=1)
        # A model may deliberately open a material by title; identify an opening excerpt explicitly.
        chunk = (hits or chunks)[0]
        if len(chunk["text"]) > 8000:
            self.gaps.append(f"The extracted passage for {item['title']} exceeds 8,000 characters.")
            return {"error": self.gaps[-1]}
        passage = {
            k: item[k]
            for k in (
                "title",
                "kind",
                "citation",
                "sourceKey",
                "documentId",
                "role",
                "sourceKind",
                "provenance",
            )
        }
        material_id = item["id"]
        if hit and "ocrChunkId" in target:
            material_id = f"{material_id}-ocr{target['ocrChunkId']}"
        passage.update(
            id=f"{material_id}-{chunk['id']}",
            text=chunk["text"],
            startWord=chunk["startWord"] + 1,
            endWord=chunk["endWord"],
            matched=bool(hits),
            textChecksum=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            excerptChecksum=hashlib.sha256(chunk["text"].encode("utf-8")).hexdigest(),
        )
        if hit or doc:
            passage["provenance"] = {**passage["provenance"], "openedAt": timezone.now().isoformat()}
        if hit:
            passage.update(open=target, pages=pages)
            if hit["open"].get("kind") != "caselaw" or hit["metadata"].get("approvedForDrafting"):
                passage["discoveredFrom"] = "library"
        elif doc:
            raw = doc.get("raw") or {}
            if doc["kind"] == "case_note" or any(
                isinstance(raw.get(k), str) and raw[k].strip() for k in ("text", "body", "content")
            ):
                passage["discoveredFrom"] = "case_file"
        if doc and doc.get("hasFile"):
            passage["fileId"] = doc["id"]
        for previous in self.passages:
            if previous["id"] == passage["id"] and (previous["textChecksum"], previous.get("pages")) != (
                passage["textChecksum"],
                passage.get("pages"),
            ):
                passage["id"] += f'-{passage["textChecksum"][:12]}-' + "-".join(map(str, pages))
                break
        if not any(p["id"] == passage["id"] for p in self.passages):
            self.passages.append(passage)
        return passage


def _recent_turns(review):
    # A wider search or a previous revision must not silently expand the evidence for this turn.
    prior = ParagraphReview.objects.filter(
        message__conversation_id=review.message.conversation_id,
        message_id__lt=review.message_id,
        status="complete",
        draft_id=review.draft_id,
        scope=review.scope,
        target__key=review.target["key"],
        target__index=review.target["index"],
        target__revision=review.target["revision"],
        target__sessionRevision=review.target["sessionRevision"],
        target__factDigest=review.target["factDigest"],
    )
    if review.scope == "library":
        prior = prior.filter(target__libraryQuery=review.target["libraryQuery"])
    prior = prior.order_by("-message_id")[:2]
    return [
        {
            "question": item.question,
            "finding": item.result.get("finding"),
            "sources": [p["title"] for p in item.result.get("passages", [])],
        }
        for item in reversed(list(prior))
    ]


def _check_replacement(client, target, claim, replacement, passages):
    passages = [p for p in passages if p["role"] not in STYLE_ONLY_ROLES]
    if not passages:
        return {"accepted": False, "reason": "Example wording cannot support a change to this claim."}
    comparison = {
        "before": target["paragraph"],
        "sentenceToReplace": claim,
        "after": replacement,
        "templateInstructions": target["instructions"],
        "excerpts": [{key: p[key] for key in ("id", "title", "kind", "role", "text")} for p in passages],
    }
    prompt = render_prompt("case_chat.check_paragraph_edit", comparison=json.dumps(comparison))
    try:
        answer = parse_json_reply(
            client.complete(
                system=prompt.system,
                user=prompt.user,
                model=prompt.default_model,
                reasoning_level=prompt.default_reasoning_level,
                temperature=0.1,
            )
        )
    except (ValueError, OpenAIBackendError):
        answer = None
    if isinstance(answer, dict) and answer.get("decision") == "reject":
        return {
            "accepted": False,
            "reason": str(answer.get("reason") or "The proposed edit needs review.")[:1200],
        }
    sources = {p["id"]: p["text"] for p in passages}
    evidence = answer.get("evidence") if isinstance(answer, dict) else None
    unsupported = answer.get("unsupportedQuote") if isinstance(answer, dict) else None
    if isinstance(evidence, list) and evidence and answer.get("decision") == "accept":
        if not isinstance(unsupported, str) or not unsupported.strip() or unsupported not in claim:
            return {
                "accepted": False,
                "reason": "The wording check could not locate its disputed claim in the sentence being replaced.",
            }
        checked = []
        for quote in evidence:
            if not isinstance(quote, dict):
                break
            key, text = quote.get("id"), quote.get("quote")
            if (
                not isinstance(key, str)
                or not isinstance(text, str)
                or not text.strip()
                or text not in sources.get(key, "")
            ):
                break
            checked.append({"id": key, "quote": text})
        else:
            return {"accepted": True, "unsupportedQuote": unsupported, "evidence": checked}
    return {"accepted": False, "reason": "The wording check did not return verifiable source quotations."}


def review_paragraph(review, progress):
    tools = ReviewTools(
        review.draft, review.scope, progress, library_query=review.target.get("libraryQuery", "")
    )
    target = review.target
    query = (review.question[:500] + " " + target["paragraph"][:1450]).strip()
    # Give every review a reproducible starting point, including reviews with AI off.
    hits = tools.run("search_materials", {"query": query})
    for key in hits.get("ids", [])[:2]:
        tools.run("open_passage", {"id": key, "query": query})
    if tools.library_query:
        candidates = tools.run("search_library", {})
        if candidates["ids"]:
            tools.run("open_passage", {"id": candidates["ids"][0], "query": tools.library_query})
    config = SourceConfiguration.effective_settings("openai", {"enabled": settings.AI_DRAFTING_ENABLED})
    enabled = str(config.get("enabled", "")).lower() in {"1", "true", "yes", "on"}
    edit = (
        review.wants_edit
        and target["canSuggest"]
        and review.scope == "selected"
        and not tools.selection_changed
    )
    context = {
        "paragraph": target["paragraph"],
        "question": review.question,
        "scope": review.scope,
        "editEnabled": edit,
        "instructions": target.get("instructions", []),
        "priorTurns": [] if tools.selection_changed else _recent_turns(review),
    }
    finding = (
        "Review the passages below against the selected paragraph."
        if tools.passages
        else "No matching readable passage was found in the material searched."
    )
    method = "AI was off. CLARA used text matching to look for passages."
    replacement = ""
    cited = []
    outcomes = [*tools.passages, {"coverageGaps": tools.gaps, "librarySearch": tools.library_report}]
    if enabled:
        method = "The model did not complete the review. The available lookup results are shown."
        try:
            client = OpenAICompatibleClient()
            native = True
            messages = []
            for remaining in reversed(range(MAX_CALLS + 1)):
                progress("Assessing the paragraph against the opened passages")
                prompt = render_prompt(
                    "case_chat.paragraph_review",
                    context=json.dumps(context),
                    inventory=json.dumps(tools.inventory()),
                    outcomes=json.dumps(outcomes),
                    remaining=remaining,
                    protocol="Request one native function when supported. Otherwise return one JSON tool request.",
                )
                assistant = None
                if native:
                    if not messages:
                        messages = [
                            {"role": "system", "content": prompt.system},
                            {"role": "user", "content": prompt.user},
                        ]
                    try:
                        answer, assistant = client.tool_turn(
                            messages,
                            schemas=tools.schemas() if remaining else [],
                            model=prompt.default_model,
                            reasoning_level=prompt.default_reasoning_level,
                        )
                    except OpenAIBackendError as exc:
                        detail = str(exc).casefold()
                        if not (
                            any(term in detail for term in ("tool", "function", "strict"))
                            and any(
                                term in detail
                                for term in ("unsupported", "not support", "unknown", "unrecognized")
                            )
                        ):
                            raise
                        native = False
                        messages = []
                if not native:
                    progress("Assessing the paragraph against the opened passages")
                    raw = client.complete(
                        system=prompt.system,
                        user=prompt.user,
                        model=prompt.default_model,
                        reasoning_level=prompt.default_reasoning_level,
                        temperature=0.1,
                    )
                    answer = parse_json_reply(raw)
                if not isinstance(answer, dict):
                    break
                if "tool" in answer and remaining:
                    outcome = tools.run(answer["tool"], answer.get("arguments"))
                    outcomes.append({"tool": answer["tool"], "outcome": outcome})
                    if assistant:
                        messages.extend(
                            [
                                assistant,
                                {
                                    "role": "tool",
                                    "tool_call_id": assistant["tool_calls"][0]["id"],
                                    "content": json.dumps({"outcome": outcome, "remaining": remaining - 1}),
                                },
                            ]
                        )
                    else:
                        native = False  # The endpoint used the JSON-in-message protocol.

                    continue
                citations = answer.get("citations")
                opened = {p["id"] for p in tools.passages}
                if (
                    not isinstance(answer.get("finding"), str)
                    or not answer["finding"].strip()
                    or not isinstance(citations, list)
                    or not all(isinstance(c, str) and c in opened for c in citations)
                    or (opened and not citations)
                    or "tool" in answer
                ):
                    break
                # With no opened evidence only a deterministic coverage statement is supportable.
                if citations:
                    cited = list(dict.fromkeys(citations))
                    finding = answer["finding"].strip()[:4000]
                    suggested = answer.get("replacementClaim")
                    claim = answer.get("originalClaim")
                    can_replace = (
                        edit
                        and isinstance(claim, str)
                        and bool(claim.strip())
                        and target["paragraph"].count(claim) == 1
                    )
                    if (
                        can_replace
                        and isinstance(suggested, str)
                        and 0 < len(suggested.strip()) <= 8000
                        and not re.search(r"[\r\n]|<br\s*/?>", suggested, re.I)
                    ):
                        replacement = target["paragraph"].replace(claim, suggested.strip(), 1)
                method = (
                    "AI reviewed the opened passages."
                    if citations
                    else "AI requested lookups. No passage was cited."
                )
                break
        except (OpenAIBackendError, ValueError) as exc:
            logger.info(
                "Paragraph review %s returned no model assessment (%s)", review.pk, type(exc).__name__
            )
    edit_check = None
    if replacement and replacement != target["paragraph"]:
        progress("Checking the proposed paragraph against its cited excerpts")
        edit_check = _check_replacement(
            client, target, claim, replacement, [p for p in tools.passages if p["id"] in cited]
        )
        if not edit_check["accepted"]:
            tools.gaps.append("Edit withheld. " + edit_check["reason"])
            replacement = ""
    return {
        "editCheck": edit_check,
        "finding": finding,
        "method": method,
        "citations": cited,
        "passages": tools.passages,
        "gaps": list(dict.fromkeys(tools.gaps)),
        "trace": tools.calls,
        "inventoryCount": len(tools.items),
        "librarySearch": tools.library_report,
    }, replacement

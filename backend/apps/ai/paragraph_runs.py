"""Start and resume paragraph reviews in the case thread that requested them."""

import logging
import re
import threading
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone

from apps.ai.chat_history import ThreadChanged, cancel_reviews, conversation_for_user
from apps.ai.models import ChatConversation, ChatMessage, ParagraphReview
from apps.ai.paragraph_review import review_paragraph
from apps.drafting import operations
from apps.drafting.generation_jobs import active_job
from apps.drafting.models import DraftDocument
from apps.drafting.revisions import locked_draft_with_session
from apps.drafting.review_excerpts import ExcerptChanged, excerpt_key, selection_for, selection_is_intact
from apps.drafting.paragraphs import model_edit_policy, revised_editor_state, section_paragraph
from apps.drafting.source_bindings import selected_fact_digest
from apps.drafting.resume import WORKSPACE_MODES
from apps.matters.models import Matter
from apps.matters.services import user_can_access_matter

logger = logging.getLogger(__name__)

PROGRESS_LABELS = {
    "Reading the saved paragraph",
    "Reading the selected drafting material",
    "Searching available material",
    "Searching the local law library",
    "Reading a source passage",
    "Assessing the paragraph against the opened passages",
    "Checking the proposed paragraph against its cited excerpts",
    "Saving the review",
}


class ReviewConflict(RuntimeError):
    pass


def target_for(draft, selection):
    if type(selection.get("revision")) is not int:
        raise ValueError("Select a saved draft revision.")
    if selection["revision"] != draft.revision:
        raise ReviewConflict("This draft changed. Reopen it and select the current paragraph.")
    key = selection.get("key")
    index = selection.get("index")
    section, paragraph, _, _ = section_paragraph(draft, key, index)
    if len(paragraph) > 16000:
        raise ValueError("This paragraph is too long to review in one turn.")
    unlocked, instructions = model_edit_policy(draft, section)
    return {
        "draftId": draft.pk,
        "sessionId": draft.session_id,
        "revision": draft.revision,
        "sessionRevision": draft.session.revision,
        "factDigest": selected_fact_digest(draft.session),
        "key": key,
        "index": index,
        "label": section.get("label") or key,
        "title": draft.title,
        "paragraph": paragraph,
        "canSuggest": unlocked,
        "instructions": instructions,
    }


def resolve_selection(matter, selection):
    draft = (
        DraftDocument.objects.select_related("session__template", "template")
        .filter(
            pk=selection["draftId"], session__matter=matter, session__mode__in=WORKSPACE_MODES["drafting"]
        )
        .first()
    )
    if not draft:
        raise LookupError("Draft paragraph unavailable for this case.")
    return draft, target_for(draft, selection)


def _query():
    return ParagraphReview.objects.select_related(
        "draft__session__matter", "draft__template", "message__conversation__user", "operation"
    )


def _fail(run_id, reason, *, last_update=None):
    with transaction.atomic():
        active = ParagraphReview.objects.select_for_update().filter(pk=run_id, status="running")
        if last_update is not None:
            active = active.filter(updated_at=last_update)
        run = active.first()
        if run:
            run.status, run.progress = "failed", reason
            run.save(update_fields=["status", "progress", "updated_at"])
            ChatMessage.objects.filter(pk=run.message_id).update(content=reason)


def _proposal(run, draft, replacement, user, origin):
    t = run.target
    if (draft.revision, draft.session.revision, selected_fact_digest(draft.session)) != (
        t["revision"],
        t["sessionRevision"],
        t["factDigest"],
    ):
        raise ReviewConflict(
            "The draft or its selected material changed. Select the current paragraph again."
        )
    section, paragraph, start, end = section_paragraph(draft, t["key"], t["index"])
    if origin == "ai" and not model_edit_policy(draft, section)[0]:
        raise ReviewConflict("This paragraph now uses locked template wording.")
    revised_editor_state(draft, t["key"], t["index"], paragraph, replacement)
    body = section["body"][:start] + replacement + section["body"][end:]
    return operations.propose(
        draft,
        "replace_component",
        origin=origin,
        requested_by=user,
        rationale="Paragraph revision proposed in case chat.",
        payload={
            "stableKey": t["key"],
            "body": body,
            "structuredContent": {"origin": origin},
            "paragraphReview": {
                "runId": str(run.pk),
                "factDigest": t["factDigest"],
                "revision": t["revision"],
                "sessionRevision": t["sessionRevision"],
                "index": t["index"],
                "original": paragraph,
                "replacement": replacement,
            },
        },
    )


def execute(run_id):
    run = _query().filter(pk=run_id, status="running").first()
    if not run:
        return
    try:
        user = run.message.conversation.user

        def progress(label):
            current_user = get_user_model().objects.filter(pk=user.pk, is_active=True).first()
            matter = Matter.objects.filter(pk=run.draft.session.matter_id).first()
            if not user_can_access_matter(current_user, matter):
                raise ReviewConflict("Access to this case changed before the review finished.")
            if (
                not DraftDocument.objects.filter(
                    pk=run.draft_id, session__revision=run.target["sessionRevision"]
                ).exists()
                or selected_fact_digest(run.draft.session) != run.target["factDigest"]
            ):
                raise ReviewConflict("The selected drafting material changed. Start a fresh review.")
            if not ParagraphReview.objects.filter(pk=run_id, status="running").update(
                progress=label, updated_at=timezone.now()
            ):
                raise ReviewConflict("This review is no longer active.")

        progress("Reading the selected drafting material")
        result, replacement = review_paragraph(run, progress)
        progress("Saving the review")
        with transaction.atomic():
            run = ParagraphReview.objects.select_for_update().filter(pk=run_id, status="running").first()
            if not run:
                return
            draft = locked_draft_with_session(run.draft_id, run.target["sessionId"])
            if (
                draft.session.revision != run.target["sessionRevision"]
                or selected_fact_digest(draft.session, lock=True) != run.target["factDigest"]
            ):
                raise ReviewConflict("The selected drafting material changed. Start a fresh review.")
            if (
                replacement
                and replacement != run.target["paragraph"]
                and not run.message.conversation.archived_at
            ):
                try:
                    run.operation = _proposal(run, draft, replacement, user, "ai")
                except (ValueError, ReviewConflict) as exc:
                    result["gaps"].append(str(exc))
            run.status, run.progress, run.result = "complete", "", result
            run.save()
            ChatMessage.objects.filter(pk=run.message_id).update(content=result["finding"])
    except ReviewConflict as exc:
        _fail(run_id, str(exc))
    except Exception:
        logger.exception("Paragraph review %s failed", run_id)
        _fail(run_id, "The paragraph review was interrupted. Start a fresh review to try again.")


def launch(run_id):
    def work():
        close_old_connections()
        try:
            execute(run_id)
        finally:
            close_old_connections()

    threading.Thread(target=work, name=f"paragraph-review-{run_id}", daemon=True).start()


def start(*, matter, chat, body):
    selection = body.get("selection")
    question = body.get("content")
    scope = body.get("scope", "selected")
    library_query = body.get("libraryQuery", "") if scope == "library" else ""
    if scope == "library" and (
        not isinstance(library_query, str) or not 1 <= len(library_query.strip()) <= 500
    ):
        raise ValueError("Enter the terms or citation to look for in the local law library.")
    library_query = library_query.strip()
    if (
        not isinstance(selection, dict)
        or type(selection.get("draftId")) is not int
        or not isinstance(question, str)
        or not 0 < len(question.strip()) <= 2000
        or re.search(r"[\x00\ud800-\udfff]", question + library_query)
        or scope not in ("selected", "case_file", "library")
        or type(body.get("wantsEdit", False)) is not bool
    ):
        raise ValueError("Supply a saved paragraph, a question and a valid material selection.")
    try:
        run_id = UUID(str(body.get("requestId")))
    except ValueError as exc:
        raise ValueError("A valid request ID is required.") from exc
    with transaction.atomic():
        get_user_model().objects.select_for_update(no_key=True).only("id").get(pk=chat["user"].pk)
        previous = _query().filter(pk=run_id).first()
        if previous:
            conv = previous.message.conversation
            if (
                conv.user_id == chat["user"].pk
                and conv.scope_key == chat["scope_key"]
                and (not body.get("threadId") or str(conv.pk) == str(body["threadId"]))
                and all(
                    previous.target.get(k) == selection.get(k)
                    for k in ("draftId", "revision", "key", "index")
                )
                and previous.target.get("libraryQuery", "") == library_query
                and previous.question == question.strip()
                and previous.scope == scope
                and previous.wants_edit == body.get("wantsEdit", False)
            ):
                if conv.archived_at:
                    raise ThreadChanged
                return previous
            raise ValueError("This request ID has already been used.")
        draft, target = resolve_selection(matter, selection)
        if library_query:
            target["libraryQuery"] = library_query
            target["jurisdiction"] = matter.jurisdiction
        conversation = conversation_for_user(**chat)
        if body.get("threadId") and str(body["threadId"]) != str(conversation.pk):
            raise ThreadChanged
        conversation = type(conversation).objects.select_for_update(no_key=True).get(pk=conversation.pk)
        if conversation.archived_at or (body.get("threadId", ...) is None and conversation.messages.exists()):
            raise ThreadChanged
        active = ParagraphReview.objects.filter(message__conversation=conversation, status="running").first()
        if active and not expire_if_stalled(active):
            raise ReviewConflict("Another paragraph review is running in this conversation.")
        selection_note = f'{target["title"]} · {target["label"]}, paragraph {target["index"] + 1} (revision {target["revision"]})'
        ChatMessage.objects.create(
            conversation=conversation,
            role="user",
            content=question.strip(),
            metadata={"selectionLabel": selection_note},
        )
        message = ChatMessage.objects.create(
            conversation=conversation,
            role="assistant",
            content="Reviewing the selected paragraph.",
            metadata={"paragraphReviewTurn": True},
        )
        try:
            run = ParagraphReview.objects.create(
                pk=run_id,
                draft=draft,
                message=message,
                target=target,
                question=question.strip(),
                scope=scope,
                wants_edit=body.get("wantsEdit", False),
            )
        except IntegrityError as exc:
            raise ReviewConflict("This request is already being processed. Reopen the conversation.") from exc
        conversation.save(update_fields=["updated_at"])
        if not settings.TESTING:
            transaction.on_commit(lambda: launch(run.pk))
    if settings.TESTING:
        execute(run.pk)
    return _query().get(pk=run.pk)


def _scoped_review(matter, user, thread_id, run_id):
    try:
        run_id = UUID(str(run_id))
        thread_id = int(str(thread_id))
    except (ValueError, TypeError) as exc:
        raise LookupError("Paragraph review unavailable.") from exc
    return ParagraphReview.objects.filter(
        pk=run_id,
        draft__session__matter=matter,
        message__conversation__user=user,
        message__conversation__kind=ChatConversation.CASE,
        message__conversation__scope_key=str(matter.pk),
        message__conversation_id=thread_id,
    )


@transaction.atomic
def select_excerpt(*, matter, user, body):
    allowed = {"action", "threadId", "reviewId", "passageId", "excerptChecksum"}
    if set(body) != allowed:
        raise ValueError("Select an opened excerpt from the displayed review.")
    reviews = _scoped_review(matter, user, body["threadId"], body["reviewId"])
    conversation = (
        ChatConversation.objects.select_for_update(no_key=True)
        .filter(pk=body["threadId"], user=user, kind=ChatConversation.CASE, scope_key=str(matter.pk))
        .first()
    )
    run = reviews.select_for_update(of=("self",)).first() if conversation else None
    if not run:
        raise LookupError("Paragraph review unavailable.")
    if conversation.archived_at:
        raise ThreadChanged
    if run.status != "complete" or run.scope not in {"case_file", "library"}:
        raise ReviewConflict("Select an excerpt from a completed discovery review.")
    passage = next(
        (
            p
            for p in run.result["passages"]
            if p["id"] == body["passageId"] and p.get("discoveredFrom") == run.scope
        ),
        None,
    )
    if not passage or body["excerptChecksum"] != passage["excerptChecksum"]:
        raise ReviewConflict("This excerpt is unavailable. Reopen the source to review it.")
    draft = locked_draft_with_session(run.draft_id, run.target["sessionId"])
    session = draft.session
    field = "selected_source_results" if run.scope == "library" else "selected_curated_facts"
    entries = getattr(session, field) or []
    key = excerpt_key(passage)
    existing = next((entry for entry in entries if isinstance(entry, dict) and entry.get("id") == key), None)
    if existing is not None:
        if (
            not selection_is_intact(existing)
            or (existing.get("snippet") if run.scope == "library" else existing.get("text"))
            != passage["text"]
            or (existing.get("metadata") or {}).get("excerptChecksum") != passage["excerptChecksum"]
        ):
            raise ReviewConflict(
                "This selection has since been edited. Review the current drafting material."
            )
        return {"sessionRevision": session.revision, "added": False}
    if (
        draft.revision != run.target["revision"]
        or session.revision != run.target["sessionRevision"]
        or selected_fact_digest(session, lock=True) != run.target["factDigest"]
    ):
        raise ReviewConflict("The draft or selected material changed. Review the current paragraph again.")
    if active_job(session):
        raise ReviewConflict(
            "This drafting session is generating a document. Review the selection after generation finishes."
        )
    try:
        _, entry = selection_for(passage, user, matter)
    except ExcerptChanged as exc:
        raise ReviewConflict(str(exc)) from exc
    setattr(session, field, [*entries, entry])
    session.save(update_fields=[field, "updated_at"])
    return {"sessionRevision": session.revision, "added": True}


def progress_snapshot(*, matter, user, thread_id, run_id):
    run = (
        _scoped_review(matter, user, thread_id, run_id).only("id", "status", "progress", "updated_at").first()
    )
    if not run:
        raise LookupError("Paragraph review unavailable.")
    # Terminal reasons can include source or template details. Only active stage
    # labels are public to the progress UI; the authorized thread holds the result.
    return {
        "id": str(run.pk),
        "status": run.status,
        "stage": (
            (run.progress if run.progress in PROGRESS_LABELS else "Reviewing the saved paragraph")
            if run.status == "running"
            else ""
        ),
        "refreshThread": run.status != "running" or timezone.now() - run.updated_at > timedelta(minutes=10),
    }


@transaction.atomic
def stop(*, matter, user, thread_id, run_id):
    reviews = _scoped_review(matter, user, thread_id, run_id)
    conversation = (
        ChatConversation.objects.select_for_update(no_key=True)
        .filter(pk=thread_id, scope_key=str(matter.pk), user=user, kind=ChatConversation.CASE)
        .first()
    )
    run = reviews.select_for_update(of=("self",)).only("id", "status").first() if conversation else None
    if not run:
        raise LookupError("Paragraph review unavailable.")
    if run.status == "cancelled":
        return
    if conversation.archived_at:
        raise ThreadChanged
    if run.status != "running":
        raise ReviewConflict("This review already finished. Open its result.")
    cancel_reviews(reviews)


def expire_if_stalled(run):
    if run.status == "running" and timezone.now() - run.updated_at > timedelta(minutes=10):
        _fail(
            run.pk,
            "The review stopped reporting progress. Start a fresh review to try again.",
            last_update=run.updated_at,
        )
        run.refresh_from_db()
        return run.status != "running"
    return False


def review_dict(run, *, digests=None):
    expire_if_stalled(run)
    digests = {} if digests is None else digests
    if run.draft.session_id not in digests:
        digests[run.draft.session_id] = selected_fact_digest(run.draft.session)
    proposal = None
    if run.operation:
        op = run.operation
        proposal = {
            "id": op.pk,
            "status": op.status,
            "origin": op.origin,
            "appliedRevision": op.result.get("draftRevision"),
            "replacement": op.payload["paragraphReview"]["replacement"],
        }
    return {
        "id": str(run.pk),
        "status": run.status,
        "progress": run.progress,
        "target": run.target,
        "factsChanged": run.target.get("factDigest") != digests[run.draft.session_id],
        "currentRevision": run.draft.revision,
        "currentSessionRevision": run.draft.session.revision,
        "scope": run.scope,
        "question": run.question,
        "result": run.result,
        "proposal": proposal,
    }


def attach_reviews(messages, conversation):
    if not messages or not conversation:
        return
    digests = {}
    runs = {
        run.message_id: review_dict(run, digests=digests)
        for run in ParagraphReview.objects.filter(message__conversation=conversation)
        .select_related("draft__session", "operation")
        .defer(
            "draft__plain_text",
            "draft__sections",
            "draft__editor_state",
            "draft__session__draft_plan",
            "draft__session__selected_curated_facts",
        )
    }
    for msg in messages:
        if msg["id"] in runs:
            msg["review"] = runs[msg["id"]]
            if msg["review"]["status"] == "complete":
                msg["content"] = msg["review"]["result"]["finding"]
            elif msg["review"]["status"] in {"cancelled", "failed"}:
                msg["content"] = msg["review"]["progress"]


@transaction.atomic
def propose_wording(*, user, matter, run_id, replacement):
    try:
        run_id = UUID(str(run_id))
    except ValueError as exc:
        raise ValueError("A valid review ID is required.") from exc
    if (
        not isinstance(replacement, str)
        or not 0 < len(replacement.strip()) <= 8000
        or re.search(r"[\x00\ud800-\udfff\r\n]|<br\s*/?>", replacement, re.I)
    ):
        raise ValueError("Enter one replacement paragraph.")
    run = (
        ParagraphReview.objects.select_for_update(of=("self",))
        .filter(pk=run_id, draft__session__matter=matter, message__conversation__user=user)
        .first()
    )
    if not run:
        raise LookupError("Paragraph review unavailable.")
    if run.status != "complete" or run.operation_id or run.message.conversation.archived_at:
        raise ReviewConflict("This review cannot accept another proposal. Start a fresh review.")
    replacement = replacement.strip()
    if replacement == run.target["paragraph"]:
        raise ValueError("The replacement is identical to the saved paragraph.")
    run.operation = _proposal(run, run.draft, replacement, user, "human")
    run.save(update_fields=["operation", "updated_at"])
    return run

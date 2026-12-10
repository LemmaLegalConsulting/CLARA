"""Explicit, read-only case-chat commands. Results stay in the requesting user's thread."""

import re
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Window

from apps.ai.chat_history import ThreadChanged, lock_current_conversation
from apps.ai.models import ChatMessage, ParagraphReview
from apps.drafting.models import DraftDocument
from apps.drafting.resume import WORKSPACE_MODES
from apps.matters.evidence_search import MAX_CHARACTERS, find_evidence

COMMANDS = {
    "/drafts": "Find saved drafts",
    "/reviews": "My pending paragraph decisions",
    "/find": "Find a phrase in local case evidence",
}
LIMIT = 10


def is_command(content):
    # A slash in a signature (/s/), a path or a citation is ordinary text.
    return bool(re.match(r"^/[A-Za-z][A-Za-z0-9_-]*(?:\s|$)", content))


def _inventory(command, matter, user):
    if command == "/drafts":
        records = (
            DraftDocument.objects.filter(
                session__matter=matter, session__mode__in=WORKSPACE_MODES["drafting"]
            )
            .annotate(total=Window(Count("pk")))
            .order_by("-updated_at", "-pk")
        )
        rows = list(records.values("id", "session_id", "title", "total")[:LIMIT])
        items = [
            {
                "kind": "draft",
                "draftId": row["id"],
                "sessionId": row["session_id"],
                "label": row["title"] or "Untitled draft",
            }
            for row in rows
        ]
    else:
        records = (
            ParagraphReview.objects.filter(
                message__conversation__user=user,
                message__conversation__scope_key=str(matter.pk),
                message__conversation__archived_at__isnull=True,
                draft__session__matter=matter,
                operation__status="proposed",
                operation__requested_by=user,
                status="complete",
            )
            .annotate(total=Window(Count("pk")))
            .order_by("-updated_at", "-pk")
        )
        rows = list(
            records.values("id", "message__conversation_id", "draft__title", "target__index", "total")[:LIMIT]
        )
        items = [
            {
                "kind": "review",
                "reviewId": str(row["id"]),
                "threadId": row["message__conversation_id"],
                "label": f'{row["draft__title"]} · paragraph {row["target__index"] + 1}',
            }
            for row in rows
        ]
    return {"items": items, "total": rows[0]["total"] if rows else 0}


@transaction.atomic
def run(*, matter, chat, content, thread_id=..., request_id=None):
    if len(content) > 500 or re.search(r"[\x00\ud800-\udfff]", content):
        raise ValueError("Enter a short case-chat command.")
    if request_id is not None:
        request_id = str(UUID(str(request_id)))
    conversation = lock_current_conversation(**chat)
    if thread_id is not ... and thread_id is not None and str(conversation.pk) != str(thread_id):
        raise ThreadChanged
    if request_id:
        previous = ChatMessage.objects.filter(
            conversation__user=chat["user"],
            conversation__scope_key=chat["scope_key"],
            conversation__kind=chat["kind"],
            role="assistant",
            metadata__commandRequestId=request_id,
        ).first()
        if previous:
            if previous.conversation_id != conversation.pk:
                raise ThreadChanged
            if previous.metadata["commandInput"] != content:
                raise ValueError("That request ID was already used for a different command.")
            return {"threadId": conversation.pk, "message": previous.content, **previous.metadata}
    if thread_id is None and conversation.messages.exists():
        raise ThreadChanged
    parts = content.split(maxsplit=1)
    command = parts[0].casefold()
    argument = parts[1] if len(parts) == 2 else ""
    metadata = {"caseCommand": True, "commandInput": content, "commandRequestId": request_id}
    if command == "/find":
        result = find_evidence(matter, argument)
        metadata["evidenceSearch"] = result
        message = (
            f"Found the phrase in {result['matched']} of {result['searched']} locally readable records. "
            f"Showing {len(result['hits'])} excerpts. CLARA searched case notes and documents without AI. "
            "The search excludes CLARA work product and document notifications."
        )
        if result["truncated"]:
            message += f" For {result['truncated']} records, only the first {MAX_CHARACTERS:,} characters were searched."
        if result["remoteOnly"] or result["unavailable"] or result["overLimit"]:
            message += (
                f" Skipped records: {result['remoteOnly']} download-only, {result['unavailable']} without "
                f"readable text, {result['overLimit']} beyond the record limit."
            )
    elif command in COMMANDS and not argument:
        inventory = _inventory(command, matter, chat["user"])
        metadata["inventory"] = inventory
        count = inventory["total"]
        noun = "saved drafts" if command == "/drafts" else "pending paragraph decisions"
        message = f"Showing {len(inventory['items'])} of {count} {noun}. CLARA looked these up without AI."
    else:
        message = "Available commands are /drafts, /reviews, and /find followed by a phrase."
    ChatMessage.objects.create(
        conversation=conversation, role="user", content=content, metadata={"caseCommand": True}
    )
    ChatMessage.objects.create(
        conversation=conversation, role="assistant", content=message, metadata=metadata
    )
    conversation.save(update_fields=["updated_at"])
    return {"threadId": conversation.pk, "message": message, **metadata}

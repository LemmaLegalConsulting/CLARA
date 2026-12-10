"""Small persistence boundary for per-user AI conversations."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.ai.models import ChatConversation, ChatMessage


class ThreadChanged(Exception):
    """The named conversation no longer accepts new messages."""


def conversation_for_user(*, user, kind, scope_key="default"):
    conversation = ChatConversation.objects.filter(user=user, kind=kind, scope_key=str(scope_key), archived_at__isnull=True).first()
    return conversation or ChatConversation.objects.create(user=user, kind=kind, scope_key=str(scope_key))


def messages_for_user(*, user, kind, scope_key="default", conversation_id=None):
    if conversation_id:
        conversation = ChatConversation.objects.filter(
            id=conversation_id, user=user, kind=kind, scope_key=str(scope_key)
        ).first()
        if not conversation:
            return []
    else:
        conversation = conversation_for_user(user=user, kind=kind, scope_key=scope_key)
    return [
        {
            "id": message.id,
            "role": message.role,
            "content": message.content,
            **message.metadata,
            "createdAt": message.created_at.isoformat(),
        }
        for message in conversation.messages.all()
    ]


def current_conversation(*, user, kind, scope_key="default"):
    """The conversation new messages go to, or None -- never creates one."""
    return ChatConversation.objects.filter(
        user=user, kind=kind, scope_key=str(scope_key), archived_at__isnull=True
    ).first()


def _message_dicts(conversation):
    if conversation is None:
        return []
    return [
        {
            "id": message.id,
            "role": message.role,
            "content": message.content,
            **message.metadata,
            "createdAt": message.created_at.isoformat(),
        }
        for message in conversation.messages.all()
    ]


def read_conversation(*, user, kind, scope_key="default", conversation_id=None):
    """Read a conversation without creating one.

    With an id, exactly that conversation of this user and scope, or
    LookupError: an explicit thread that does not resolve must never be
    answered with some other conversation, or with an empty one that looks
    like it. Without an id, the current conversation, which may not exist yet.
    Returns (conversation_or_None, messages).
    """
    if conversation_id:
        if not str(conversation_id).isascii() or not str(conversation_id).isdecimal() or len(str(conversation_id)) > 19:
            raise LookupError("No such conversation.")
        conversation = ChatConversation.objects.filter(
            id=conversation_id, user=user, kind=kind, scope_key=str(scope_key)
        ).first()
        if conversation is None:
            raise LookupError("No such conversation.")
    else:
        conversation = current_conversation(user=user, kind=kind, scope_key=scope_key)
    return conversation, _message_dicts(conversation)


def is_current_thread(*, user, kind, scope_key="default", thread_id=None):
    """Whether a write that names a thread names the one writes go to.

    No thread named means "the current one", as before. A named thread that
    has since been archived -- another window started a new chat -- is not
    current, and a message meant for it must not land in a different one.
    """
    if not thread_id:
        return True
    current = current_conversation(user=user, kind=kind, scope_key=scope_key)
    return current is not None and str(current.id) == str(thread_id)


@transaction.atomic
def append_message(*, user, kind, scope_key="default", role, content, metadata=None):
    conversation = conversation_for_user(user=user, kind=kind, scope_key=scope_key)
    message = ChatMessage.objects.create(
        conversation=conversation,
        role=role,
        content=content,
        metadata=metadata or {},
    )
    # Updating the parent lets future conversation-list features sort correctly.
    ChatConversation.objects.filter(pk=conversation.pk).update(updated_at=message.created_at)
    return message


def cancel_reviews(reviews):
    """Stop running reviews under the caller's transaction, including their chat messages."""
    rows = list(reviews.filter(status="running").select_for_update(of=("self",))
                .order_by("pk").values_list("pk", "message_id"))
    if rows:
        reason = "This paragraph review was stopped."
        reviews.filter(pk__in=[pk for pk, _ in rows]).update(
            status="cancelled", progress=reason, updated_at=timezone.now()
        )
        ChatMessage.objects.filter(pk__in=[message for _, message in rows]).update(content=reason)


def _withdraw_review_proposals(conversation):
    if conversation.kind != ChatConversation.CASE:
        return
    from apps.ai.models import ParagraphReview
    from apps.drafting.models import DraftOperation

    # Lock reviews before reading their operation IDs. A finishing worker or a
    # concurrent wording proposal must either finish first or see the closed thread.
    reviews = ParagraphReview.objects.select_for_update(of=("self",)).filter(message__conversation=conversation)
    operation_ids = list(reviews.order_by("pk").values_list("operation_id", flat=True))
    cancel_reviews(reviews)
    DraftOperation.objects.filter(pk__in=operation_ids, status="proposed").update(
        status="rejected", resolved_at=timezone.now()
    )


def lock_current_conversation(user, kind, scope_key):
    get_user_model().objects.select_for_update(no_key=True).only("id").get(pk=user.pk)
    current = conversation_for_user(user=user, kind=kind, scope_key=scope_key)
    return ChatConversation.objects.select_for_update(no_key=True).get(pk=current.pk)


@transaction.atomic
def clear_messages(*, user, kind, scope_key="default", thread_id=None):
    conversation = lock_current_conversation(user, kind, scope_key)
    if thread_id and str(conversation.pk) != str(thread_id):
        raise ThreadChanged
    _withdraw_review_proposals(conversation)
    conversation.messages.all().delete()


@transaction.atomic
def archive_current_conversation(*, user, kind, scope_key="default", expected_thread=...):
    get_user_model().objects.select_for_update(no_key=True).only("id").get(pk=user.pk)
    conversation = ChatConversation.objects.select_for_update(no_key=True).filter(
        user=user, kind=kind, scope_key=scope_key, archived_at__isnull=True
    ).first()
    actual_id = conversation.pk if conversation else None
    if expected_thread is not ... and str(expected_thread) != str(actual_id):
        raise ThreadChanged
    if conversation is None:
        return
    _withdraw_review_proposals(conversation)
    conversation.archived_at = timezone.now()
    conversation.save(update_fields=["archived_at"])


@transaction.atomic
def begin_case_reply(*, user, kind, scope_key, thread_id=...):
    conversation = lock_current_conversation(user, kind, scope_key)
    if thread_id is None and conversation.messages.exists():
        raise ThreadChanged
    if thread_id is not ... and thread_id is not None and str(conversation.pk) != str(thread_id):
        raise ThreadChanged
    anchor = conversation.messages.order_by("-pk").values_list("pk", flat=True).first()
    # Paragraph findings and command snapshots have their own scope. Normal
    # conversation should not disclose them to a provider on a later turn.
    ordinary = (conversation.messages.filter(paragraphreview__isnull=True)
                .exclude(metadata__has_key="caseCommand").exclude(metadata__has_key="selectionLabel")
                .exclude(metadata__has_key="paragraphReviewTurn"))
    history = list(ordinary.values("role", "content"))
    return conversation.pk, anchor, history


@transaction.atomic
def save_case_reply(*, user, kind, scope_key, thread_id, last_message_id, question, reply):
    conversation = lock_current_conversation(user, kind, scope_key)
    if conversation.pk != thread_id or (last_message_id and not conversation.messages.filter(pk=last_message_id).exists()):
        raise ThreadChanged
    conversation.messages.create(role="user", content=question)
    conversation.messages.create(role="assistant", content=reply["message"], metadata={
        "toolsUsed": reply.get("toolsUsed", []), "actions": reply.get("actions", []),
    })
    conversation.save(update_fields=["updated_at"])


def conversation_list(*, user, kind, scope_key="default"):
    conversations = ChatConversation.objects.filter(user=user, kind=kind, scope_key=str(scope_key)).prefetch_related("messages")
    return [{"id": item.id, "active": item.archived_at is None, "updatedAt": item.updated_at.isoformat(), "preview": (item.messages.first().content[:90] if item.messages.first() else "New chat")} for item in conversations]

"""Typed, reviewable operations on a draft document.

A change to a filing is described before it happens: which component moves,
what replaces it, and why. Deterministic code validates the description and
applies it, which keeps "regenerate this section" a patch against a known
component rather than a wholesale replacement of the editor's contents.

Proposing and applying are separate steps so a proposal can be reviewed,
rejected, or produced by something that is not allowed to write documents
directly.
"""

from django.db import transaction
from django.utils import timezone

from apps.drafting.components import ensure_components, record_sections
from apps.drafting.models import DocumentComponent, DraftOperation
from apps.drafting.paragraphs import model_edit_policy, revised_editor_state, section_paragraph
from apps.drafting.revisions import locked_draft_with_session
from apps.drafting.review_excerpts import ExcerptChanged, check_selected_materials
from apps.drafting.source_bindings import bind_current_versions, bind_review_passages, selected_fact_digest


class OperationError(ValueError):
    """A proposed operation does not describe a change this document can make."""


TARGETED_OPERATIONS = {"replace_component", "delete_component", "move_component", "revert_component"}
OPERATION_TYPES = {choice for choice, _label in DraftOperation.OPERATION_TYPES}


def _sections(draft):
    return [dict(section) for section in (draft.sections or [])]


def _index_of(sections, stable_key):
    for index, section in enumerate(sections):
        if section.get("key") == stable_key:
            return index
    return None


def _required_text(payload, key, *, allow_blank=False):
    value = payload.get(key)
    if not isinstance(value, str) or (not allow_blank and not value.strip()):
        raise OperationError(f"'{key}' is required for this operation.")
    return value


def _resolve_component(draft, target_component, payload):
    if target_component is not None:
        if target_component.document_id != draft.id:
            raise OperationError("The target component belongs to another document.")
        return target_component
    stable_key = str(payload.get("stableKey") or payload.get("key") or "").strip()
    if not stable_key:
        raise OperationError("This operation needs a target component.")
    component = DocumentComponent.objects.filter(
        document=draft, stable_key=stable_key, removed_at__isnull=True
    ).first()
    if not component:
        raise OperationError(f"No live component '{stable_key}' in this document.")
    return component


def propose(draft, operation_type, *, payload=None, target_component=None, rationale="", origin="human", requested_by=None):
    """Validate a described change and record it as a proposal."""
    if operation_type not in OPERATION_TYPES:
        raise OperationError(f"Unsupported operation type '{operation_type}'.")
    ensure_components(draft)
    payload = dict(payload or {})
    component = None
    if operation_type in TARGETED_OPERATIONS:
        component = _resolve_component(draft, target_component, payload)

    if operation_type == "replace_component":
        # An empty body is a legitimate result: a deterministic block can render
        # to nothing, and validation is what reports that, not this layer.
        _required_text(payload, "body", allow_blank=True)
    elif operation_type == "insert_component":
        _required_text(payload, "key")
        _required_text(payload, "body", allow_blank=True)
        if _index_of(_sections(draft), payload["key"]) is not None:
            raise OperationError(f"Component '{payload['key']}' is already in this document.")
    elif operation_type == "move_component":
        if not isinstance(payload.get("position"), int):
            raise OperationError("'position' must be an integer for a move.")
    elif operation_type == "revert_component":
        sequence = payload.get("sequence")
        if not isinstance(sequence, int):
            raise OperationError("'sequence' must be an integer for a revert.")
        if not component.versions.filter(sequence=sequence).exists():
            raise OperationError(f"Version {sequence} does not exist for this component.")

    return DraftOperation.objects.create(
        document=draft,
        operation_type=operation_type,
        target_component=component,
        payload=payload,
        rationale=rationale,
        origin=origin,
        requested_by=requested_by,
    )


def _apply_replace(draft, sections, operation):
    index = _index_of(sections, operation.target_component.stable_key)
    if index is None:
        raise OperationError("The component this operation targets is no longer in the document.")
    payload = operation.payload or {}
    structured = {
        key: value
        for key, value in (payload.get("structuredContent") or {}).items()
        if key not in {"key", "label", "body"}
    }
    sections[index] = {**sections[index], **structured, "body": payload["body"]}
    if payload.get("label"):
        sections[index]["label"] = payload["label"]
    return sections


def _apply_insert(draft, sections, operation):
    payload = operation.payload or {}
    section = {
        "key": payload["key"],
        "label": payload.get("label") or payload["key"],
        "body": payload["body"],
        **{
            key: value
            for key, value in (payload.get("structuredContent") or {}).items()
            if key not in {"key", "label", "body"}
        },
    }
    if payload.get("componentType"):
        section["blockType"] = payload["componentType"]
    position = payload.get("position")
    if isinstance(position, int):
        sections.insert(max(0, min(position, len(sections))), section)
    else:
        sections.append(section)
    return sections


def _apply_delete(draft, sections, operation):
    stable_key = operation.target_component.stable_key
    remaining = [section for section in sections if section.get("key") != stable_key]
    if len(remaining) == len(sections):
        raise OperationError("The component this operation targets is no longer in the document.")
    return remaining


def _apply_move(draft, sections, operation):
    index = _index_of(sections, operation.target_component.stable_key)
    if index is None:
        raise OperationError("The component this operation targets is no longer in the document.")
    section = sections.pop(index)
    position = max(0, min(operation.payload["position"], len(sections)))
    sections.insert(position, section)
    return sections


def _apply_revert(draft, sections, operation):
    index = _index_of(sections, operation.target_component.stable_key)
    if index is None:
        raise OperationError("The component this operation targets is no longer in the document.")
    version = operation.target_component.versions.filter(sequence=operation.payload["sequence"]).first()
    if not version:
        raise OperationError("The version this operation targets no longer exists.")
    sections[index] = {
        "key": operation.target_component.stable_key,
        "label": operation.target_component.label,
        "body": version.body,
        **(version.structured_content or {}),
    }
    return sections


APPLIERS = {
    "replace_component": _apply_replace,
    "insert_component": _apply_insert,
    "delete_component": _apply_delete,
    "move_component": _apply_move,
    "revert_component": _apply_revert,
}


class StaleProposal(OperationError):
    """The reviewed draft or its selected material has changed."""


def apply(operation, *, reviewer=None):
    """Apply a proposed operation and record the resulting component versions."""
    if "paragraphReview" not in operation.payload and operation.status != "proposed":
        raise OperationError(f"This operation was already {operation.status}.")
    draft = operation.document
    original_operation = operation
    with transaction.atomic():
        editor_state = None
        if "paragraphReview" in operation.payload:
            draft = locked_draft_with_session(operation.document_id, draft.session_id)
            session = draft.session
            operation = DraftOperation.objects.select_for_update().get(pk=operation.pk)
            guard = operation.payload["paragraphReview"]
            if reviewer is None or reviewer.pk != operation.requested_by_id:
                raise OperationError("This paragraph decision belongs to its reviewer.")
            if operation.status == "applied":
                return draft
            if operation.status != "proposed":
                raise StaleProposal(f"This proposal was already {operation.status}.")
            if draft.revision != guard["revision"] or session.revision != guard["sessionRevision"] or selected_fact_digest(session, lock=True) != guard.get("factDigest"):
                raise StaleProposal("The draft or its selected material changed. Review the current paragraph again.")
            try:
                if operation.origin == "ai":
                    check_selected_materials(session)
            except ExcerptChanged as exc:
                raise StaleProposal(str(exc)) from exc
            try:
                section, original, _, _ = section_paragraph(draft, operation.target_component.stable_key, guard["index"])
                if original != guard["original"] or (operation.origin == "ai" and not model_edit_policy(draft, section)[0]):
                    raise StaleProposal("The paragraph or its template edit permissions changed. Review it again.")
                editor_state = revised_editor_state(draft, operation.target_component.stable_key, guard["index"],
                                                    guard["original"], guard["replacement"])
            except StaleProposal:
                raise
            except ValueError as exc:
                raise OperationError(str(exc)) from exc
        sections = APPLIERS[operation.operation_type](draft, _sections(draft), operation)
        origin = "rollback" if operation.operation_type == "revert_component" else operation.origin
        record_sections(draft, sections, origin=origin, instruction=operation.rationale, editor_state=editor_state)
        if editor_state is not None:
            bind_current_versions(draft, component_id=operation.target_component_id)
        component = operation.target_component
        if component is not None:
            component.refresh_from_db()
        current = component.current_version if component else None
        if editor_state is not None and current:
            from apps.ai.models import ParagraphReview
            run = ParagraphReview.objects.get(pk=guard["runId"], operation=operation)
            passages = [p for p in run.result["passages"] if operation.origin == "ai" and p["id"] in run.result["citations"]]
            bind_review_passages(current, guard["runId"], passages)
        operation.status = "applied"
        operation.resolved_at = timezone.now()
        operation.result = {"componentVersionSequence": current.sequence if current else None}
        if editor_state is not None:
            operation.result["draftRevision"] = draft.revision
            operation.result["reviewedBy"] = reviewer.pk
        operation.save(update_fields=["status", "resolved_at", "result"])
    if original_operation is not operation:
        original_operation.refresh_from_db()
    return draft


def reject(operation, note="", *, reviewer=None):
    guarded = "paragraphReview" in operation.payload
    if guarded and (reviewer is None or reviewer.pk != operation.requested_by_id):
        raise OperationError("This paragraph decision belongs to its reviewer.")
    updated = DraftOperation.objects.filter(pk=operation.pk, status="proposed").update(
        status="rejected", decision_note=note, resolved_at=timezone.now()
    )
    operation.refresh_from_db()
    if not updated and guarded and operation.status != "rejected":
        raise StaleProposal(f"This proposal was already {operation.status}.")
    if not updated and not guarded:
        raise OperationError(f"This operation was already {operation.status}.")
    return operation


def propose_and_apply(draft, operation_type, **kwargs):
    """Record and immediately apply a change made by an already-approved action."""
    operation = propose(draft, operation_type, **kwargs)
    apply(operation)
    return operation


def visible_to(operation, user):
    return "paragraphReview" not in operation.payload or operation.status == "applied" or operation.requested_by_id == user.pk


def operation_to_dict(operation):
    return {
        "id": operation.id,
        "documentId": operation.document_id,
        "operationType": operation.operation_type,
        "targetComponentKey": operation.target_component.stable_key if operation.target_component else None,
        "payload": operation.payload,
        "rationale": operation.rationale,
        "status": operation.status,
        "origin": operation.origin,
        "decisionNote": operation.decision_note,
        "result": operation.result,
        "requestedBy": operation.requested_by.get_username() if operation.requested_by else None,
        "createdAt": operation.created_at.isoformat(),
        "resolvedAt": operation.resolved_at.isoformat() if operation.resolved_at else None,
    }

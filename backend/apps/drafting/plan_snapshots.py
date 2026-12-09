"""Public representations of the catalog entries embedded in drafting plans."""

import json
from collections import defaultdict

from apps.templates_app.serializers import public_source_metadata


def _public_snapshot(snapshot):
    if not isinstance(snapshot, dict):
        return {}
    if "metadata" not in snapshot:
        return snapshot
    metadata = snapshot["metadata"]
    if not isinstance(metadata, dict):
        return {**snapshot, "metadata": {}}
    return {**snapshot, "metadata": public_source_metadata(metadata, snapshot.get("sourceKind"))}


def public_plan(plan):
    if not isinstance(plan, dict) or "available_templates" not in plan:
        return plan
    rows = plan["available_templates"]
    return {**plan, "available_templates": [_public_snapshot(row) for row in rows] if isinstance(rows, list) else []}


def retain_saved_snapshots(saved, edited):
    if not isinstance(saved, dict) or "available_templates" not in saved or not isinstance(edited, dict):
        return edited
    submitted = edited.get("available_templates")
    if not isinstance(submitted, list):
        return edited
    original = saved["available_templates"]
    projected = public_plan(saved)["available_templates"]
    if submitted == projected:
        return {**edited, "available_templates": original}
    if not isinstance(original, list):
        return edited

    # A partial replacement can keep or reorder individual editions. Match the
    # entire displayed entry: the template ID alone can name multiple editions.
    matches = defaultdict(list)
    for row, public in zip(original, projected):
        matches[json.dumps(public, sort_keys=True)].append(row)

    restored = []
    for row in submitted:
        candidates = matches.get(json.dumps(row, sort_keys=True))
        if candidates:
            if any(other != candidates[-1] for other in candidates):
                raise ValueError("The edited list cannot distinguish between saved template editions.")
            row = candidates.pop()
        restored.append(row)
    return {**edited, "available_templates": restored}

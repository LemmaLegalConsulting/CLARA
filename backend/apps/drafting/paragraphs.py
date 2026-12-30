"""Address a nonblank paragraph in the saved section body and its Lexical state."""

import re
from copy import deepcopy
from difflib import SequenceMatcher


def spans(body):
    return [
        match.span()
        for match in re.finditer(r"(?:(?!<br\s*/?>)[^\r\n])+", body, re.I)
        if match.group().strip()
    ]


def section_paragraph(draft, key, index):
    section = next((item for item in draft.sections if item.get("key") == key), None)
    if section and type(index) is int and index >= 0:
        body = section.get("body") or ""
        parts = spans(body)
        if index < len(parts):
            start, end = parts[index]
            return section, body[start:end], start, end
    raise ValueError("This paragraph is no longer available. Open the saved draft to select it again.")


def model_edit_policy(draft, section):
    template = draft.template or draft.session.template
    block = template.blocks.filter(key=section.get("key")).first() if template else None
    unlocked = section.get("aiLatitude") != "locked" and (not block or block.ai_latitude != "locked")
    return unlocked, block.ai_instructions if block else []


def revised_editor_state(draft, key, index, original, replacement):
    """Preserve unaffected paragraphs and inline formatting when patching text."""
    state = deepcopy(draft.editor_state or {})
    block = (state.get("blocks") or {}).get(key)
    if not block:
        return state
    paragraphs = []
    for node in block.get("root", {}).get("children", []):
        runs = node.get("children", [])
        if node.get("type") != "paragraph" or any(run.get("type") != "text" for run in runs):
            raise ValueError("This section has rich content that needs to be edited in Drafting.")
        text = "".join(run.get("text", "") for run in runs)
        if text.strip():
            paragraphs.append((text, runs))
    if index >= len(paragraphs) or paragraphs[index][0] != original:
        raise ValueError("The editor formatting and saved text differ. Review this section in Drafting.")
    _, runs = paragraphs[index]
    # Match words, punctuation and whitespace. An entire replacement word inherits one
    # run's style. Unchanged words keep their original styling even across run boundaries.
    owners = [index for index, run in enumerate(runs) for _ in run.get("text", "")]
    old = list(re.finditer(r"\w+|[^\w\s]|\s+", original))
    new = list(re.finditer(r"\w+|[^\w\s]|\s+", replacement))
    matcher = SequenceMatcher(None, [m.group() for m in old], [m.group() for m in new])
    parts = [[] for _ in runs]
    for tag, a, b, c, d in matcher.get_opcodes():
        offset = old[a].start() if a < len(old) else len(original)
        if tag == "equal":
            for pos in range(offset, old[b - 1].end()):
                parts[owners[pos]].append(original[pos])
        elif c < d:
            owner = owners[min(offset, len(owners) - 1)]
            parts[owner].append(replacement[new[c].start() : new[d - 1].end()])
    for run, pieces in zip(runs, parts):
        run["text"] = "".join(pieces)
    return state

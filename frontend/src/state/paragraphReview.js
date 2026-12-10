export function paragraphChoices(body = "") {
  return body.split(/<br\s*\/?>|[\r\n]+/gi).filter((line) => line.trim());
}

export function selectionFromSearch(search) {
  const params = new URLSearchParams(search);
  const number = (name) => {
    const raw = params.get(name);
    return /^\d+$/.test(raw ?? "") && Number.isSafeInteger(Number(raw)) ? Number(raw) : null;
  };
  const draftId = number("draft");
  const revision = number("revision");
  const index = number("paragraph");
  const key = params.get("section");
  return draftId && revision !== null && index !== null && key ? { draftId, revision, index, key } : null;
}

export function selectionSearch({ draftId, revision, index, key }) {
  return "?" + new URLSearchParams({ draft: draftId, revision, paragraph: index, section: key });
}

export function isCurrentReview(review) {
  return !review.factsChanged && review.target.revision === review.currentRevision && review.target.sessionRevision === review.currentSessionRevision;
}

export function activeReview(messages) {
  return messages.find((message) => message.review?.status === "running")?.review;
}

export function updateReviewStage(messages, id, stage) {
  return messages.map((message) => message.review?.id === id && message.review.status === "running"
    ? { ...message, review: { ...message.review, progress: stage } }
    : message);
}

export function lookupOutcome(call) {
  if (typeof call.result === "string") return "Opened " + call.result;
  if (Array.isArray(call.result)) return call.result.length ? "Found " + call.result.join(", ") : "No matches";
  if (call.result?.error) return call.result.error;
  if (call.result?.matches === 0) return "No matches";
  return "";
}

export function draftParagraphs(drafts) {
  return (drafts || []).flatMap((draft) => (draft.sections || []).flatMap((block) =>
    paragraphChoices(block.body).map((text, index) => ({
      label: `${draft.title} · ${block.label}, ¶${index + 1} · ${text.slice(0, 60)}`,
      target: { draftId: draft.id, revision: draft.revision, key: block.key, index },
    }))
  ));
}

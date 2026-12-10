import { paths } from "../routes/paths.js";

export function isCaseCommand(input) {
  return /^\/[A-Za-z][A-Za-z0-9_-]*(?:\s|$)/.test(input.trim());
}

export function caseCommandHref(caseKey, item) {
  const validId = (id) => Number.isSafeInteger(id) && id > 0;
  if (item.kind === "draft" && validId(item.draftId) && validId(item.sessionId)) {
    return paths.draft(caseKey, item.sessionId, item.draftId);
  }
  if (item.kind === "review" && validId(item.threadId) && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(item.reviewId)) {
    return paths.chatThread(caseKey, item.threadId) + "#review-" + item.reviewId;
  }
  return null;
}

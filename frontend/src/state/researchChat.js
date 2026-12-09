import { chatThreadView } from "./chatThreads.js";

// History reads can cross a submission in flight. A read started after the
// submission settled can replace its local transcript, including edits made elsewhere.
export function researchChatView({ routeId, history, turn, currentId }) {
  const { readOnly } = chatThreadView({ routeThreadId: routeId, currentThreadId: currentId });
  const ready = history?.routeId === routeId && Boolean(history.loaded);
  const visibleTurn = ready && !readOnly && turn?.threadId === currentId ? turn : null;
  // A failed send removes only its optimistic message. A history loaded in
  // the meantime can include other changes and must survive that rollback.
  const hasNewerTranscript = visibleTurn && (visibleTurn.pending || visibleTurn.revision > history.revision)
    && !(visibleTurn.error && visibleTurn.baseHistory !== history);
  const messages = hasNewerTranscript ? visibleTurn.messages : ready ? history.messages : [];
  return { ready, readOnly, messages, visibleTurn };
}

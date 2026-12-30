import React, { useEffect, useState } from "react";

import { api } from "../api/client.js";
import { useSavedSessions } from "../hooks/useSavedSessions.js";
import { draftParagraphs } from "../state/paragraphReview.js";

export function DraftParagraphPicker({ caseKey, onAttach }) {
  const [open, setOpen] = useState(false);
  const [sessionId, setSessionId] = useState("");
  const [options, setOptions] = useState([]);
  const [choice, setChoice] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const sessions = useSavedSessions(caseKey, { enabled: open });
  useEffect(() => {
    setChoice("");
    setOptions([]);
    setError("");
    if (!sessionId) return undefined;
    const controller = new AbortController();
    setLoading(true);
    api.sessionDrafts(sessionId, { signal: controller.signal }).then(({ drafts }) => {
      if (!controller.signal.aborted) setOptions(draftParagraphs(drafts));
    }).catch((err) => {
      if (!controller.signal.aborted) setError(err.message);
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [sessionId]);

  return <div className="review-selection">
    <button className="text-link-button" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>Attach a draft paragraph</button>
    {open && <>
      <label>Drafting session <select value={sessionId} onChange={(e) => setSessionId(e.target.value)}>
        <option value="">Choose a session</option>
        {sessions.sessions.filter((s) => s.draftCount > 0).map((s) => <option value={s.id} key={s.id}>
          {s.goal || s.templateTitle || "Drafting session"} · #{s.id}
        </option>)}
      </select></label>
      {sessions.hasMore && <button className="text-link-button" type="button" disabled={sessions.loading} onClick={sessions.loadMore}>Load more sessions</button>}
      {sessions.loading && <small role="status">Loading drafting sessions…</small>}
      {!sessions.loading && !sessions.error && !sessions.hasMore && !sessions.sessions.some((s) => s.draftCount > 0) && <p>No saved drafts for this case.</p>}
      {(sessions.error || error) && <p role="alert">{sessions.error || error}</p>}
      {sessionId && (loading ? <p role="status">Loading saved paragraphs…</p> : options.length > 0
        ? <><label>Saved paragraph <select value={choice} onChange={(e) => setChoice(e.target.value)}>
          <option value="">Choose a paragraph</option>
          {options.map((opt, index) => <option key={index} value={index}>{opt.label}</option>)}
        </select></label><button className="btn btn-light" type="button" disabled={choice === ""} onClick={() => onAttach(options[Number(choice)].target)}>Attach paragraph</button></>
        : !error && <p>There are no saved paragraphs in this session.</p>)}
    </>}
  </div>;
}

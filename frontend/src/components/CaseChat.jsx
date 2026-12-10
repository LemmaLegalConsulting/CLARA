import React, { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { History, Loader2, Plus, Send, Trash2 } from "lucide-react";

import { api } from "../api/client.js";
import { isConflict } from "../api/errors.js";
import { caseCommandHref, isCaseCommand } from "../state/caseCommands.js";
import { chatThreadView } from "../state/chatThreads.js";
import { DraftParagraphPicker } from "./DraftParagraphPicker.jsx";
import { ParagraphReview, ParagraphSelection } from "./ParagraphReview.jsx";
import { activeReview, updateReviewStage } from "../state/paragraphReview.js";
import LegalServerSaveButton from "./LegalServerSaveButton.jsx";
import { chatTranscriptNote } from "./chatTranscript.js";
import { MarkdownResponse } from "./MarkdownResponse.jsx";
import { PanelHeading } from "./PanelHeading.jsx";

const starterPrompts = [
  { id: "about", label: "What's the case about?", prompt: "What's this case about?" },
  { id: "next", label: "Best next steps", prompt: "What's the next step I should take?" },
  { id: "timeline", label: "What happened so far?", prompt: "What's happened in this case so far?" },
];

function cleanMessage(text = "") {
  return text.replace(/<br\s*\/?>/gi, "\n");
}

// `threadId` is the thread the URL names (null for the current chat), and
// `onThreadChange(id | null)` moves the URL. The screen never substitutes one
// conversation for another: a thread that does not open says so.
export function CaseChat({ matter, onAction, legalserverSave = null, threadId = null, onThreadChange, selection = null, onSelectionChange, draftHref, onDraftChanged, initialReviewOptions }) {
  const { hash } = useLocation();
  const [messages, setMessages] = useState([]);
  const [displayedThreadId, setDisplayedThreadId] = useState(null);
  const [pollError, setPollError] = useState("");
  const [currentThreadId, setCurrentThreadId] = useState(null);
  const [threadMissing, setThreadMissing] = useState(false);
  const [staleThread, setStaleThread] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [error, setError] = useState("");
  const [showHistory, setShowHistory] = useState(true);
  const [threads, setThreads] = useState([]);
  const [commands, setCommands] = useState({});
  const commandRequest = useRef(null);
  const composer = useRef(null);
  const [selectionNotice, setSelectionNotice] = useState("");
  const [delivery, setDelivery] = useState(null);
  const [savingToLegalServer, setSavingToLegalServer] = useState(false);

  const [scope, setScope] = useState(initialReviewOptions?.scope || "selected");
  const [libraryQuery, setLibraryQuery] = useState(initialReviewOptions?.libraryQuery || "");
  const [wantsEdit, setWantsEdit] = useState(Boolean(initialReviewOptions?.wantsEdit));
  const [selectionReady, setSelectionReady] = useState(false);
  const requestRef = useRef(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const runningId = activeReview(messages)?.id;
  const running = Boolean(runningId);
  const view = chatThreadView({ routeThreadId: threadId ?? displayedThreadId, currentThreadId });
  const readOnly = view.readOnly || staleThread;
  const selectedThreadId = view.readOnly ? String(view.viewing) : "";

  function readHistory(data) {
    if (displayedThreadId !== data.threadId) {
      commandRequest.current = null;
      requestRef.current = null;
    }
    setMessages(data.messages || []);
    setThreads(data.threads || []);
    setDisplayedThreadId(data.threadId ?? null);
    setCurrentThreadId(data.currentThreadId ?? null);
    setStaleThread(!threadId && data.threadId != null && data.threadId !== data.currentThreadId);
  }


  useEffect(() => {
    setInput("");
    setError("");
    setThreadMissing(false);
    setDisplayedThreadId(null);
    setCurrentThreadId(null);
    setPollError("");
    setStaleThread(false);
    setDelivery(null);
    if (!matter) {
      setMessages([]);
      setHistoryLoading(false);
      return undefined;
    }
    setHistoryLoading(true);
    const controller = new AbortController();
    // Reading only: opening the chat never starts a conversation.
    api.caseChatHistory(matter.id, threadId, { signal: controller.signal })
      .then((response) => {
        readHistory(response);
        setCommands(response.commands || {});
      })
      .catch((err) => {
        if (controller.signal.aborted || err?.name === "AbortError") return;
        if (err.status === 404) {
          setMessages([]);
          setThreadMissing(true);
          return;
        }
        setError(err.message || "Could not load case chat history.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false);
      });
    return () => controller.abort();
  }, [matter?.id, threadId]);

  useEffect(() => {
    const anchor = hash.slice(1);
    if (!historyLoading && anchor.startsWith("review-")) document.getElementById(anchor)?.scrollIntoView();
  }, [threadId, hash, historyLoading]);

  async function refresh(thread) {
    const data = await api.caseChatHistory(matter.id, thread);
    if (!mounted.current) return;
    readHistory(data);
  }

  useEffect(() => {
    const thread = threadId || displayedThreadId;
    if (!runningId || !thread) { setPollError(""); return undefined; }
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    async function poll() {
      try {
        const status = await api.caseChatReviewProgress(matter.id, thread, runningId, { signal });
        if (signal.aborted) return;
        setPollError("");
        if (status.refreshThread) {
          const data = await api.caseChatHistory(matter.id, thread, { signal });
          if (signal.aborted) return;
          readHistory(data);
          if (!activeReview(data.messages)) return;
        } else {
          setMessages((current) => updateReviewStage(current, runningId, status.stage));
        }
      } catch (err) {
        if (signal.aborted) return;
        if ([401, 403, 404].includes(err.status)) {
          setMessages([]);
          setError("This review is no longer available. Reopen the conversation to see its current history.");
          return;
        }
        setPollError(err.message || "Could not read review progress.");
      }
      timer = setTimeout(poll, 1800);
    }
    timer = setTimeout(poll, 1200);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [runningId, matter?.id, displayedThreadId, threadId]);

  async function reviewParagraph(content, target, materialScope, edit, query = libraryQuery) {
    if (busy || historyLoading || readOnly) return;
    const payload = { action: "review_paragraph", selection: target, content, scope: materialScope,
      libraryQuery: materialScope === "library" ? query : "",
      wantsEdit: edit && materialScope === "selected", threadId: view.writeThreadId };
    const signature = JSON.stringify(payload);
    if (requestRef.current?.signature !== signature) requestRef.current = { signature, id: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const data = await api.caseChat(matter.id, { ...payload, requestId: requestRef.current.id });
      if (!mounted.current) return;
      if (!threadId && onThreadChange) {
        onThreadChange(data.threadId, target, { scope: materialScope, libraryQuery: query, wantsEdit: edit });
        return;
      }
      await refresh(data.threadId);
      setInput("");
      setShowHistory(true);
      requestRef.current = null;
    } catch (err) {
      if (!mounted.current) return;
      if (err.data?.conflict === "thread") setStaleThread(true);
      else setError(err.message);
    } finally { if (mounted.current) setBusy(false); }
  }

  async function reviewDecision(review, action, replacement) {
    setBusy(true);
    setError("");
    let decisionError = "";
    try {
      if (action === "stop") {
        await api.caseChat(matter.id, { action: "stop_review", reviewId: review.id, threadId: view.writeThreadId });
      } else if (action === "propose") {
        await api.caseChat(matter.id, { action: "propose_wording", reviewId: review.id, replacement, threadId: view.writeThreadId });
      } else {
        const { draft } = await api.decideDraftOperation(review.target.draftId, review.proposal.id, { decision: action });
        if (mounted.current && action === "apply") {
          onDraftChanged?.(draft);
          if (selection?.draftId === draft.id && selection.key === review.target.key && selection.index === review.target.index) {
            onSelectionChange({ ...selection, revision: draft.revision });
          }
        }
      }
    } catch (err) {
      decisionError = err.message;
      if (err.data?.conflict === "thread") setStaleThread(true);
      else setError(decisionError);
    } finally {
      try { if (mounted.current) await refresh(view.writeThreadId); }
      catch (err) { if (!decisionError) setError(err.message); }
      if (mounted.current) setBusy(false);
    }
  }

  const selectionIncomplete = !selectionReady || (scope === "library" && !libraryQuery.trim());

  function attachParagraph(target) {
    setSelectionNotice("");
    setScope("selected");
    setWantsEdit(false);
    setLibraryQuery("");
    onSelectionChange(target);
  }

  async function selectExcerpt(review, passage) {
    if (busy || readOnly) return;
    setBusy(true);
    setError("");
    setSelectionNotice("");
    try {
      const result = await api.caseChat(matter.id, { action: "select_excerpt", threadId: view.writeThreadId,
        reviewId: review.id, passageId: passage.id, excerptChecksum: passage.excerptChecksum });
      if (!mounted.current) return;
      attachParagraph({ draftId: review.target.draftId, revision: review.target.revision, key: review.target.key, index: review.target.index });
      setSelectionNotice(result.added ? "Excerpt added to the drafting session. You can now check the paragraph against the selected material." : "This excerpt is already selected for drafting.");
      await refresh(view.writeThreadId);
    } catch (err) {
      if (!mounted.current) return;
      if (err.data?.conflict === "thread") setStaleThread(true);
      else setError(err.message);
    } finally { if (mounted.current) setBusy(false); }
  }

  async function submitMessage(content) {
    if (!content || !matter || busy || historyLoading || readOnly) return;
    const command = isCaseCommand(content);
    if (selection && !command) return reviewParagraph(content, selection, scope, wantsEdit);
    if (command && commandRequest.current?.content !== content) {
      commandRequest.current = { content, id: crypto.randomUUID() };
    }
    const nextMessages = [...messages, { role: "user", content }];
    setMessages(nextMessages);
    setInput("");
    setBusy(true);
    setError("");
    try {
      const response = await api.caseChat(matter.id, {
        content, threadId: view.writeThreadId,
        ...(command ? { requestId: commandRequest.current.id } : {}),
      });
      if (!mounted.current) return;
      commandRequest.current = null;
      setShowHistory(true);
      setCurrentThreadId(response.threadId ?? null);
      setDisplayedThreadId(response.threadId ?? null);
      setMessages([
        ...nextMessages,
        {
          role: "assistant",
          content: response.message,
          inventory: response.inventory,
          evidenceSearch: response.evidenceSearch,
          caseCommand: response.caseCommand,
          toolsUsed: response.toolsUsed || [],
          actions: response.actions || [],
        },
      ]);
    } catch (err) {
      if (!mounted.current) return;
      if (err.data?.conflict === "thread") {
        // Another window started a new chat; this one was about to write
        // into a conversation that is no longer current.
        setMessages(messages);
        setInput(content);
        commandRequest.current = null;
        requestRef.current = null;
        setStaleThread(true);
        return;
      }
      if (command) {
        setMessages(messages);
        setInput(content);
      }
      setError(err.message || "Case chat failed.");
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  async function sendMessage(event) {
    event.preventDefault();
    await submitMessage(input.trim());
  }

  async function openCurrent() {
    if (threadId) onThreadChange?.(null);
    else {
      try { await refresh(null); }
      catch (err) { setError(err.message); }
    }
  }

  async function clearHistory() {
    if (!matter || busy || historyLoading || readOnly || !messages.length) return;
    // Clear deletes, unlike New chat, which keeps the old thread; ask first.
    if (!window.confirm("Delete this conversation? It cannot be recovered. New chat keeps it instead.")) return;
    setBusy(true);
    try {
      await api.clearCaseChatHistory(matter.id, view.writeThreadId);
      if (!mounted.current) return;
      commandRequest.current = null;
      requestRef.current = null;
      setMessages([]);
      setShowHistory(false);
    }
    catch (err) {
      if (!mounted.current) return;
      if (isConflict(err)) setStaleThread(true);
      else setError(err.message || "Could not clear case chat history.");
    }
    finally { if (mounted.current) setBusy(false); }
  }

  async function newChat() {
    if (!matter || busy || historyLoading || staleThread) return;
    setBusy(true);
    try {
      const response = await api.newCaseChat(matter.id, currentThreadId);
      if (!mounted.current) return;
      commandRequest.current = null;
      requestRef.current = null;
      setMessages([]);
      setThreads(response.threads || []);
      setCurrentThreadId(null);
      setDisplayedThreadId(null);
      setStaleThread(false);
      setShowHistory(true);
      onThreadChange?.(null);
    }
    catch (err) {
      if (!mounted.current) return;
      if (err.data?.conflict === "thread") setStaleThread(true);
      else setError(err.message || "Could not start a new case chat.");
    }
    finally { if (mounted.current) setBusy(false); }
  }

  async function saveToLegalServer() {
    if (!matter || !messages.length || !displayedThreadId || staleThread) return;
    setSavingToLegalServer(true);
    setError("");
    try {
      // One note per thread. Saving the same conversation again after a few
      // more questions replaces it, so the case file holds the whole exchange
      // once rather than a note per round trip.
      const history = await api.caseChatHistory(matter.id, displayedThreadId);
      if (!mounted.current) return;
      const scope = { matterId: matter.id, threadId: displayedThreadId };
      const note = chatTranscriptNote(history.messages, scope);
      if (activeReview(history.messages) || note.body !== chatTranscriptNote(messages, scope).body ||
          (!threadId && history.threadId !== history.currentThreadId)) {
        readHistory(history);
        setError("The conversation changed. Review its current contents before saving.");
        return;
      }
      const response = await api.saveCaseNoteToLegalServer(matter.id, {
        ...note,
        origin: "case_chat",
      });
      setDelivery(response.delivery);
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingToLegalServer(false);
    }
  }

  function selectThread(event) {
    const next = event.target.value;
    onThreadChange?.(next ? Number(next) : null);
  }

  return (
    <div className="panel chat-panel">
      <PanelHeading
        title="Case chat"
        description="Ask questions about this case file. Answers cite the documents and notes they came from."
      />
      {!matter && (
        <div className="empty-state compact-empty">
          <strong className="empty-state-title">Select a case</strong>
          <p>Choose a LegalServer matter to ask case-specific questions.</p>
        </div>
      )}
      {matter && threadMissing && (
        <div className="empty-state compact-empty" role="status">
          <strong className="empty-state-title">This conversation is not available</strong>
          <p>No chat thread with this number belongs to you on this case. No other conversation is shown in its place.</p>
          <button className="btn btn-primary" type="button" onClick={() => onThreadChange?.(null)}>Open the current chat</button>
        </div>
      )}
      {matter && !threadMissing && (
        <>
          <div className="chat-history-actions">
            <select className="form-select" aria-label="Case chat threads" value={selectedThreadId} onChange={selectThread}>
              <option value="">Current chat</option>
              {threads.filter((thread) => !thread.active).map((thread) => <option key={thread.id} value={thread.id}>{thread.preview}</option>)}
            </select>
            <button className="text-link-button" type="button" onClick={() => setShowHistory((value) => !value)}><History size={15} /> {showHistory ? "Hide history" : "View history"}</button>
            <button className="text-link-button" type="button" disabled={busy || historyLoading || staleThread} onClick={newChat}><Plus size={15} /> New chat</button>
            <button className="text-link-button danger" type="button" disabled={busy || historyLoading || readOnly || !!selectedThreadId || !messages.length} onClick={clearHistory}><Trash2 size={15} /> Clear</button>
          </div>
          <LegalServerSaveButton
            onSave={saveToLegalServer}
            busy={savingToLegalServer}
            delivery={delivery}
            bootstrapSave={legalserverSave}
            disabled={busy || running || historyLoading || staleThread || !messages.length}
          />
          <div className="chat-transcript">
            {!selection && (!messages.length || !showHistory) && (
              <div className="empty-state compact-empty">
                <p>Ask about case status, assignments, documents, facts, or next drafting steps.</p>
                <div className="starter-card-list">
                  {starterPrompts.map((starter) => (
                    <button key={starter.id} className="starter-card" type="button" disabled={busy || historyLoading || readOnly} onClick={() => submitMessage(starter.prompt)}>
                      {starter.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {showHistory && messages.map((message, index) => (
              <article key={`${message.role}-${index}`} className={`chat-message ${message.role}`}>
                {message.role === "assistant" ? <MarkdownResponse content={cleanMessage(message.content)} /> : <p>{cleanMessage(message.content)}</p>}
                {message.selectionLabel && <small>{message.selectionLabel}</small>}
                {message.review && <ParagraphReview review={message.review} matterId={matter.id} draftHref={draftHref}
                  canStop={!readOnly && !busy && !historyLoading}
                  disabled={Boolean(readOnly || busy || historyLoading || running)}
                  onDecide={reviewDecision} onPropose={(review, text) => reviewDecision(review, "propose", text)}
                  onAttach={attachParagraph} onSelectExcerpt={selectExcerpt}
                  onRecheck={(review) => reviewParagraph(review.question, { draftId: review.target.draftId, key: review.target.key, index: review.target.index, revision: review.currentRevision }, review.scope, false, review.target.libraryQuery)} />}
                {message.inventory?.items?.length > 0 && <ul>
                  {message.inventory.items.map((item) => {
                    const href = caseCommandHref(matter.routeCaseKey || matter.id, item);
                    return href && <li key={href}><Link to={href}>{item.label}</Link></li>;
                  })}
                </ul>}
                {message.evidenceSearch?.hits?.length > 0 && <ol className="evidence-search-results">
                  {message.evidenceSearch.hits.map((hit, i) => <li key={i}>
                    <strong><bdi>{hit.title}</bdi></strong>
                    <div><small>{hit.kind === "case_note" ? "Case note" : "Case document"} · Characters {hit.startCharacter}–{hit.endCharacter}{hit.dateLabel && <> · <bdi>{hit.dateLabel}</bdi></>}</small></div>
                    <blockquote dir="auto">{hit.before}<mark>{hit.match}</mark>{hit.after}</blockquote>
                  </li>)}
                </ol>}
                {message.toolsUsed?.length > 0 && <small>Used {message.toolsUsed.join(", ")}</small>}
                {message.actions?.length > 0 && (
                  <div className="action-card-list">
                    {message.actions.map((action) => (
                      <button key={action.id} className="action-card" type="button" onClick={() => onAction?.(action)}>
                        <strong>{action.title}</strong>
                        <span>{action.summary}</span>
                        {action.effect && <small>{action.effect}</small>}
                        {action.destination && <small>Goes to: {action.destination}</small>}
                      </button>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
          {(error || pollError) && <div className="inline-error">{error || pollError}</div>}
          {staleThread && (
            <div className="inline-error" role="alert">
              The conversation changed in another window. Open the current chat to continue.
              <button className="btn btn-light" type="button" onClick={openCurrent}>Open the current chat</button>
            </div>
          )}
          {view.readOnly && <p className="muted">This is an earlier conversation. It is kept as a record; start or open the current chat to ask more.</p>}
          {!selection && !readOnly && <DraftParagraphPicker caseKey={matter.routeCaseKey || matter.id} onAttach={attachParagraph} />}
          {selectionNotice && <p role="status">{selectionNotice}</p>}
          {selection && !readOnly && <ParagraphSelection key={JSON.stringify(selection)} matterId={matter.id} selection={selection} scope={scope} edit={wantsEdit}
            libraryQuery={libraryQuery} onLibraryQuery={setLibraryQuery} onScope={setScope} onEdit={setWantsEdit} onRemove={() => attachParagraph(null)} onReady={setSelectionReady} />}
          {selection && !readOnly && <button className="btn btn-light" type="button" disabled={selectionIncomplete || busy || historyLoading || running}
            onClick={() => submitMessage("What supports this paragraph, and what still needs checking?")}>Check paragraph support</button>}
          {!readOnly && Object.keys(commands).length > 0 && <details>
            <summary>Case chat commands</summary>
            <div className="button-row">{Object.entries(commands).map(([name, label]) =>
              <button type="button" className="text-link-button" key={name} disabled={busy || historyLoading}
                onClick={() => {
                  if (name === "/find") {
                    setInput(value => /^\/find(?:\s|$)/i.test(value) ? value : "/find " + value);
                    composer.current?.focus();
                  } else submitMessage(name);
                }}>{name} · {label}</button>
            )}</div>
          </details>}
          <form className="chat-compose" onSubmit={sendMessage}>
            <label className="visually-hidden" htmlFor="case-chat-input">Message</label>
            <input className="form-control"
              ref={composer}
              id="case-chat-input"
              aria-describedby="case-chat-input-help"
              value={input}
              onChange={(event) => setInput(event.target.value)}
            />
            <button className="btn btn-primary" disabled={busy || historyLoading || readOnly || (!isCaseCommand(input) && (running || (selection && selectionIncomplete))) || !input.trim()}>
              {busy ? <Loader2 className="spin" size={16} /> : <Send size={16} />} Send
            </button>
          </form>
          <p className="muted chat-compose-help" id="case-chat-input-help">{selection ? "Ask a question about the selected paragraph and its sources." : "Ask about documents, case posture, parties, or drafting strategy."}</p>
        </>
      )}
    </div>
  );
}

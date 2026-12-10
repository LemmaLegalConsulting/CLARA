import React, { useEffect, useState } from "react";
import { Link } from "react-router";
import { paths } from "../routes/paths.js";
import { api, API_BASE } from "../api/client.js";
import { isCurrentReview, lookupOutcome, selectionSearch } from "../state/paragraphReview.js";

export function ParagraphSelection({ matterId, selection, scope, edit, libraryQuery, onLibraryQuery, onScope, onEdit, onRemove, onReady }) {
  const search = selectionSearch(selection);
  const [target, setTarget] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setTarget(null);
    setError("");
    onReady(false);
    api.caseChatSelection(matterId, search, { signal: controller.signal }).then(({ target }) => {
      if (!controller.signal.aborted) {
        setTarget(target);
        onReady(true);
      }
    }).catch((err) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [matterId, search, onReady]);
  return <section className="review-selection">
    <strong>{target ? `${target.title} · ${target.label}, paragraph ${target.index + 1}` : "Selected paragraph"}</strong>
    <button className="text-link-button" type="button" onClick={onRemove}>Detach</button>
    {error && <p role="alert">{error}</p>}
    {target && <>
      <blockquote>{target.paragraph}</blockquote>
      <label>Material to inspect <select value={scope} onChange={(e) => onScope(e.target.value)}>
        <option value="selected">Selected drafting material</option>
        <option value="library">Selected material and local law library</option>
        <option value="case_file">Selected material and case file</option>
      </select></label>
      {scope === "library" && <label>Library search terms or exact citation
        <input className="form-control" maxLength={500} value={libraryQuery} onChange={(e) => onLibraryQuery(e.target.value)} />
      </label>}
      {scope === "selected" && target.canSuggest && <label><input type="checkbox" checked={edit} onChange={(e) => onEdit(e.target.checked)} /> Suggest revised wording</label>}
    </>}
  </section>;
}

function libraryHref(passage) {
  const target = passage.open;
  if (target?.kind === "content") return paths.researchPassage(target.documentSlug, target.chunkId);
  if (target?.kind === "caselaw") return paths.researchDecision(target.decisionId);
  if (target?.kind === "managed" && target.sourceUrl?.startsWith("/api/sources/managed/")) {
    return API_BASE + target.sourceUrl.slice(4);
  }
  return null;
}

export function ParagraphReview({ review, matterId, disabled, canStop, draftHref, onDecide, onPropose, onRecheck, onAttach, onSelectExcerpt }) {
  const [wording, setWording] = useState(null);
  const { target, result, proposal } = review;
  const current = isCurrentReview(review);
  const appliedHere = !review.factsChanged && proposal?.status === "applied" && proposal.appliedRevision === review.currentRevision
    && target.sessionRevision === review.currentSessionRevision;
  return <section className="paragraph-review" id={`review-${review.id}`} aria-label="Paragraph review">
    <Link to={draftHref(target)}>{target.title} · {target.label}, paragraph {target.index + 1}</Link>
    <small>Draft revision {target.revision} · {({ case_file: "Selected material and case file", library: "Selected material and local law library", selected: "Selected drafting material" })[review.scope]}</small>
    <blockquote>{target.paragraph}</blockquote>
    {review.status === "running" && <>
      <p role="status">{review.progress}…</p>
      {canStop && <button className="btn btn-light" type="button" onClick={() => onDecide(review, "stop")}>Stop review</button>}
    </>}
    {review.status === "complete" && <>
      <p>{result.method} {result.passages.length} excerpt(s) opened from an inventory of {result.inventoryCount} material(s).</p>
      {result.librarySearch && <p>Local library search for “{result.librarySearch.query}” {result.librarySearch.total === null ? "was unavailable." : `returned ${result.librarySearch.total} matches.`}
        {" "}{result.librarySearch.jurisdiction ? `Ranking used ${result.librarySearch.jurisdiction}.` : "The matter has no jurisdiction for ranking."}
        {" "}{result.librarySearch.coverage}</p>}
      {result.gaps.map((gap) => <p key={gap}>{gap}</p>)}
      {result.passages.map((passage) => <details key={passage.id}>
        <summary>{passage.title} · {passage.kind}{result.citations.includes(passage.id) ? " · cited" : ""}</summary>
        <p>{passage.text}</p>
        <small>{passage.citation} · words {passage.startWord}–{passage.endWord}{passage.matched ? "" : " · opening excerpt"}</small>
        {passage.open && <small>{[passage.provenance?.jurisdiction, passage.provenance?.court,
          passage.provenance?.effectiveDate && `Effective ${passage.provenance.effectiveDate}`,
          passage.provenance?.decisionDate, passage.provenance?.textBasis?.replaceAll("_", " "),
          passage.provenance?.treatmentStatus && `Treatment: ${passage.provenance.treatmentStatus}`].filter(Boolean).join(" · ")}</small>}
        {passage.provenance?.selectedExcerpt && <small>Selected source excerpt · original words {passage.provenance.selectedExcerpt.startWord}–{passage.provenance.selectedExcerpt.endWord}
          {passage.provenance.selectedExcerpt.pages?.length > 0 && ` · pages ${passage.provenance.selectedExcerpt.pages.join("–")}`}</small>}
        {passage.pages?.length > 0 && <small>Source pages {passage.pages.join("–")}</small>}
        {libraryHref(passage) && <a href={libraryHref(passage)} target="_blank" rel="noreferrer">Open library source</a>}
        {passage.discoveredFrom === review.scope && current && !disabled && <div>
          <p>Share this exact excerpt and its source with everyone who can open this drafting session. Drafting AI can use the selected text.</p>
          <button type="button" className="btn btn-light" onClick={() => onSelectExcerpt(review, passage)}>Select excerpt for drafting</button>
        </div>}
        {passage.fileId && <a href={api.caseDocumentFileUrl(matterId, passage.fileId)} target="_blank" rel="noreferrer">Open case file document</a>}
      </details>)}
      {result.trace.length > 0 && <details><summary>Lookup history</summary>
        <ol>{result.trace.map((call, index) => <li key={index}>{call.tool} · {call.arguments.id || ""} {call.arguments.query} {lookupOutcome(call)}</li>)}</ol>
      </details>}
      {proposal && <>
        <h4>Proposed wording</h4>
        {proposal.origin === "ai" && result.editCheck?.accepted && <details>
          <summary>Evidence for the suggested edit</summary>
          <p>Disputed wording: {result.editCheck.unsupportedQuote}</p>
          {result.editCheck.evidence.map((entry, index) => <p key={index}>
            {result.passages.find((p) => p.id === entry.id)?.title} · “{entry.quote}”
          </p>)}
        </details>}
        <blockquote>{proposal.replacement}</blockquote>
        <small>{proposal.origin === "ai" ? "AI suggestion" : "Attorney wording"} · {proposal.status}</small>
        {proposal.status === "proposed" && !disabled && <div className="button-row">
          <button type="button" className="btn btn-primary" disabled={!current} onClick={() => onDecide(review, "apply")}>Apply edit</button>
          <button type="button" className="btn btn-light" onClick={() => onDecide(review, "reject")}>Reject</button>
        </div>}
      </>}
      {!current && !appliedHere && <p>The draft or selected material changed. Open the draft to select its current text.</p>}
      {!disabled && current && !proposal && (wording === null
        ? <button className="btn btn-light" type="button" onClick={() => setWording(target.paragraph)}>Propose my wording</button>
        : <div><label>Replacement paragraph<textarea className="form-control" value={wording} onChange={(e) => setWording(e.target.value)} /></label>
          <button type="button" className="btn btn-light" disabled={!wording.trim() || wording.trim() === target.paragraph} onClick={() => onPropose(review, wording)}>Save proposal</button>
          <button type="button" className="text-link-button" onClick={() => setWording(null)}>Cancel</button></div>)}
      {!disabled && (current || appliedHere) && <div className="button-row">
        <button type="button" className="text-link-button" onClick={() => onAttach({ ...target, revision: review.currentRevision })}>Ask about this paragraph</button>
        <button type="button" className="text-link-button" onClick={() => onRecheck(review)}>Recheck {appliedHere ? "revised " : ""}paragraph</button>
      </div>}
    </>}
  </section>;
}

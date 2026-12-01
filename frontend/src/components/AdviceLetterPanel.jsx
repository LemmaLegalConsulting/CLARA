import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, Download } from "lucide-react";

import { api } from "../api/client";
import { DraftEditor } from "../editor/DraftEditor.jsx";
import { DocumentHistoryPanel } from "./DocumentHistoryPanel.jsx";
import LegalServerSaveButton from "./LegalServerSaveButton.jsx";
import { saveResponseAsFile } from "./downloadFile.js";
import {
  applyRecommendations,
  estimatePages,
  groupByTopic,
  letterContactGaps,
  moveSection,
  readingGradeLabel,
  reviewWarnings,
  selectedSections,
  toggleSection,
  assemblyWanted,
} from "./adviceLetter";
import { PanelHeading } from "./PanelHeading.jsx";

const CONDITIONS = [
  { key: "hearing_scheduled", label: "Hearing is scheduled" },
  { key: "has_3_day_notice", label: "Has a 3-day notice" },
  { key: "has_complaint", label: "Has the complaint" },
  { key: "is_subsidized", label: "Subsidized housing" },
  { key: "has_voucher", label: "Has a voucher" },
  { key: "is_month_to_month", label: "Month-to-month tenancy" },
  { key: "judgment_entered", label: "Judgment already entered" },
  { key: "magistrate_decision", label: "Magistrate decided the case" },
  { key: "has_conditions_issues", label: "Conditions/repairs problem" },
  { key: "client_not_named", label: "Client is not a named defendant" },
  { key: "rent_paid_after_notice", label: "Rent accepted after the notice" },
  { key: "voucher_terminated", label: "Voucher terminated" },
  { key: "admission_denied", label: "Denied for subsidized housing" },
];

// `draftId` is the saved letter the URL names (null for a new one) and `view`
// is "history" when the URL asks for its version history. A saved letter is
// restored as it was saved and is reassembled only when the advocate changes
// its sections. `onDraftCreated(id)` moves a new letter to its own URL, and
// `onDirtyChange` / `registerSave` let leaving the screen ask first.
export function AdviceLetterPanel({
  matter,
  authorProfile,
  legalserverSave = null,
  account = null,
  draftId = null,
  view = null,
  onDraftCreated,
  onDirtyChange,
  registerSave,
}) {
  const [catalog, setCatalog] = useState(null);
  const [delivery, setDelivery] = useState(null);
  const [savingToLegalServer, setSavingToLegalServer] = useState(false);
  const [region, setRegion] = useState("CLE");
  const [selected, setSelected] = useState([]);
  const [conditions, setConditions] = useState({});
  const [goal, setGoal] = useState("");
  const [recommendations, setRecommendations] = useState([]);
  const [preview, setPreview] = useState(null);
  const [draft, setDraft] = useState(null);
  const [draftDirty, setDraftDirty] = useState(false);
  const [letterFields, setLetterFields] = useState({
    recipientName: "",
    recipientAddress: "",
    subject: "",
    filename: "",
    letterDate: new Date().toLocaleDateString("en-US", { year: "numeric", month: "long", day: "numeric" }),
  });
  // Once the advocate types a name, stop overwriting it with a suggestion.
  const [filenameEdited, setFilenameEdited] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const contactGaps = letterContactGaps(authorProfile, { username: account?.username, email: account?.email });
  const [sendWithGaps, setSendWithGaps] = useState(false);
  const gapsBlock = contactGaps.length > 0 && !sendWithGaps;
  const draftRef = useRef(null);
  // The selection a saved letter was restored with; see assemblyWanted().
  const restoredSelectionRef = useRef(null);
  const [draftMissing, setDraftMissing] = useState(false);
  const letterFieldsRef = useRef(letterFields);
  const filenameEditedRef = useRef(filenameEdited);
  const goalRef = useRef(goal);
  const conditionsRef = useRef(conditions);
  const draftDirtyRef = useRef(false);

  letterFieldsRef.current = letterFields;
  filenameEditedRef.current = filenameEdited;
  goalRef.current = goal;
  conditionsRef.current = conditions;
  draftDirtyRef.current = draftDirty;

  const sections = catalog?.sections || [];
  const matterId = matter?.externalId || matter?.id || "";

  function setActiveDraft(nextDraft) {
    draftRef.current = nextDraft;
    setDraft(nextDraft);
    if (nextDraft) {
      setPreview((current) => {
        if (!current) return current;
        const paragraphs = (nextDraft.sections || []).flatMap((section) =>
          (section.body || "").split("\n").map((line) => line.trim()).filter(Boolean),
        );
        return { ...current, paragraphs, body: paragraphs.join("\n") };
      });
    }
  }

  useEffect(() => {
    draftRef.current = null;
    setDraft(null);
    setDraftDirty(false);
    setPreview(null);
    setSelected([]);
  }, [matterId]);

  // Open the saved letter the URL names -- read only, no reassembly.
  useEffect(() => {
    if (!matterId || !draftId || draftRef.current?.id === draftId) return undefined;
    const controller = new AbortController();
    setDraftMissing(false);
    api.adviceLetterSavedDraft(draftId, { caseKey: matter?.routeCaseKey || matterId }, { signal: controller.signal })
      .then((data) => {
        const slugs = data.advice.sectionSlugs || [];
        restoredSelectionRef.current = slugs;
        setSelected(slugs);
        if (data.advice.region !== undefined) setRegion(data.advice.region);
        setGoal(data.advice.goal || "");
        setConditions(data.advice.conditions || {});
        setLetterFields((current) => ({ ...current, ...(data.letterFields || {}) }));
        setFilenameEdited(Boolean(data.letterFields?.filename));
        setActiveDraft(data.draft);
        setPreview(data.letter);
        setDraftDirty(false);
      })
      .catch((err) => {
        if (controller.signal.aborted || err?.name === "AbortError") return;
        if (err.status === 404) setDraftMissing(true);
        else setError(err.message);
      });
    return () => controller.abort();
  }, [matterId, draftId]);

  // A new letter gets its own address as soon as it exists.
  useEffect(() => {
    if (draft?.id && !draftId) onDraftCreated?.(draft.id);
  }, [draft?.id, draftId]);

  useEffect(() => {
    onDirtyChange?.(draftDirty);
  }, [draftDirty]);
  useEffect(() => () => onDirtyChange?.(false), []);

  useEffect(() => {
    let cancelled = false;
    api
      .adviceLetterSections({ region })
      .then((data) => {
        if (!cancelled) setCatalog(data);
      })
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, [region]);

  // The case already knows who the letter goes to; making the advocate retype
  // it is how a letter ends up addressed to "[Client]".
  useEffect(() => {
    if (!matterId) return undefined;
    let cancelled = false;
    api
      .adviceLetterAddressing(matterId)
      .then(({ addressing }) => {
        if (cancelled) return;
        setLetterFields((current) => ({
          ...current,
          recipientName: current.recipientName || addressing.recipientName || "",
          recipientAddress: current.recipientAddress || addressing.recipientAddress || "",
          subject: current.subject || addressing.caseReference || "",
        }));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [matterId]);

  const runPreview = useCallback(
    async (slugs) => {
      if (!slugs.length) {
        setPreview(null);
        setDraft(null);
        return;
      }
      try {
        const data = await api.adviceLetterDraft({
          matterId,
          sectionSlugs: slugs,
          authorProfile,
          goal: goalRef.current,
          conditions: conditionsRef.current,
          includeWrapper: true,
          letterFields: letterFieldsRef.current,
          draftId: draftRef.current?.id,
          currentSections: draftRef.current?.sections,
          currentEditorState: draftRef.current?.editorState,
          // The revision the carried-forward text was edited on; a 409 means
          // another window changed the letter and nothing is overwritten.
          ...(draftRef.current ? { revision: draftRef.current.revision } : {}),
        });
        setActiveDraft(data.draft);
        setDraftDirty(false);
        setPreview(data.letter);
        // Keep the suggestion in step with the sections chosen so far, unless
        // the advocate has renamed it themselves.
        if (!filenameEditedRef.current) {
          setLetterFields((current) => ({
            ...current,
            ...(data.letterFields || {}),
            filename: data.letter.suggestedFilename || current.filename,
          }));
        }
      } catch (err) {
        setError(err.message);
      }
    },
    [matterId, authorProfile],
  );

  useEffect(() => {
    if (!assemblyWanted(selected, restoredSelectionRef.current)) return;
    runPreview(selected);
  }, [selected, runPreview]);

  async function suggest() {
    if (!matter) {
      setError("Select a case first.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const data = await api.adviceLetterRecommendations({
        matterId: matter.externalId || matter.id,
        goal,
        conditions,
        region,
      });
      setRecommendations(data.recommendations);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    setBusy(true);
    setError("");
    try {
      let currentDraft = draftRef.current;
      if (!currentDraft) throw new Error("Choose at least one section first.");
      if (draftDirtyRef.current) {
        const saved = await api.updateDraft(currentDraft.id, {
          sections: currentDraft.sections,
          plainText: currentDraft.plainText,
          editorState: currentDraft.editorState,
          // The revision these edits were made against; a 409 means another
          // window saved this letter first, and the edits stay on screen.
          revision: currentDraft.revision,
        });
        currentDraft = saved.draft;
        setActiveDraft(currentDraft);
        setDraftDirty(false);
      }
      const response = await api.adviceLetterDraftExport(currentDraft.id, {
        authorProfile,
        letterFields: letterFieldsRef.current,
      });
      await saveResponseAsFile(response, letterFields.filename || "advice-letter.docx");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function saveToLegalServer() {
    const currentDraft = draftRef.current;
    if (!currentDraft) return;
    setSavingToLegalServer(true);
    setError("");
    try {
      // Persist the editor's current state first, so what reaches the case file
      // is what is on screen rather than the last saved revision.
      const saved = await persistDraft();
      const response = await api.adviceLetterDraftToLegalServer((saved || currentDraft).id, {
        authorProfile,
        letterFields: letterFieldsRef.current,
      });
      const audit = response.auditDelivery;
      setDelivery(audit ? {
        ...response.delivery,
        status: audit.status === "failed" ? "failed" : response.delivery.status,
        message: [response.delivery.message, audit.message].filter(Boolean).join(" "),
        auditStatus: audit.status,
      } : response.delivery);
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingToLegalServer(false);
    }
  }

  useEffect(() => {
    registerSave?.(async () => Boolean(await persistDraft()));
    return () => registerSave?.(null);
  });

  async function persistDraft() {
    const currentDraft = draftRef.current;
    if (!currentDraft || !draftDirtyRef.current) return currentDraft;
    setBusy(true);
    setError("");
    try {
      const response = await api.updateDraft(currentDraft.id, {
        sections: currentDraft.sections,
        plainText: currentDraft.plainText,
        editorState: currentDraft.editorState,
        revision: currentDraft.revision,
      });
      setActiveDraft(response.draft);
      setDraftDirty(false);
      return response.draft;
    } catch (err) {
      setError(err.message);
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function redraftBlock(blockKey, instruction = "") {
    if (!draftRef.current) return;
    setBusy(true);
    setError("");
    try {
      const response = await api.regenerateDraftBlock(draftRef.current.id, blockKey, { instruction });
      setActiveDraft(response.draft);
      setDraftDirty(false);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function fillMissingField(_fieldKey, _value, sections, plainText, editorState) {
    const currentDraft = draftRef.current;
    if (!currentDraft) return;
    setBusy(true);
    setError("");
    try {
      const response = await api.updateDraft(currentDraft.id, {
        sections,
        plainText,
        editorState,
        revision: currentDraft.revision,
      });
      setActiveDraft(response.draft);
      setDraftDirty(false);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function handleDraftChange(sections, plainText, editorState) {
    const current = draftRef.current;
    if (!current) return;
    setActiveDraft({ ...current, sections, plainText, editorState });
    setDraftDirty(true);
  }

  const grouped = useMemo(() => groupByTopic(sections), [sections]);
  const chosen = useMemo(() => selectedSections(selected, sections), [selected, sections]);
  const warnings = useMemo(() => reviewWarnings(selected, sections), [selected, sections]);
  const pages = estimatePages(preview?.readability);

  return (
    <div className="panel advice-letter-panel">
      <PanelHeading
        title="Client advice letter"
        description="Pick the sections that fit this tenant. CLARA assembles them in your chosen order without AI. You can request AI separately to refine a section."
      />

      {error && <p className="error-text">{error}</p>}
      {draftMissing && (
        <div className="empty-state compact-empty" role="status">
          <strong className="empty-state-title">This letter is not available</strong>
          <p>No saved advice letter with this number belongs to this case. Nothing else is opened in its place.</p>
        </div>
      )}

      <div className="field-row">
        <label className="field">
          <span>Region</span>
          <select className="form-select" value={region} onChange={(event) => setRegion(event.target.value)}>
            <option value="">Anywhere</option>
            <option value="CLE">Cleveland</option>
            <option value="NEO">Northeast Ohio</option>
          </select>
        </label>
        <label className="field grow">
          <span>What is this letter about?</span>
          <input className="form-control"
            value={goal}
            aria-describedby="advice-goal-help"
            onChange={(event) => setGoal(event.target.value)}
          />
          <small className="muted" id="advice-goal-help">For example: the 3-day notice names a different landlord than the complaint.</small>
        </label>
      </div>

      <details className="advice-conditions">
        <summary>What is true about this case? ({Object.values(conditions).filter(Boolean).length} set)</summary>
        <div className="condition-grid">
          {CONDITIONS.map((condition) => (
            <label key={condition.key} className="checkbox">
              <input
                type="checkbox"
                checked={Boolean(conditions[condition.key])}
                onChange={(event) =>
                  setConditions({ ...conditions, [condition.key]: event.target.checked })
                }
              />
              <span>{condition.label}</span>
            </label>
          ))}
        </div>
      </details>

      <div className="panel-actions">
        <button type="button" className="btn btn-light" onClick={suggest} disabled={busy}>
          Suggest sections without AI
        </button>
        {recommendations.length > 0 && (
          <button
            className="btn btn-light"
            type="button"
            onClick={() => setSelected(applyRecommendations(selected, recommendations))}
          >
            Add all {recommendations.filter((entry) => entry.score > 0).length} suggestions
          </button>
        )}
      </div>
      {!draft && selected.length === 0 && (
        <p className="muted advice-editor-hint">
          Choose a section under <strong>All sections</strong>, or use <strong>Suggest sections</strong>,
          to open the rich-text editor.
        </p>
      )}

      {recommendations.length > 0 && (
        <section className="advice-recommendations">
          <h4>Suggested for this case</h4>
          {recommendations.map((entry) => (
            <div key={entry.section.slug} className="recommendation">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={selected.includes(entry.section.slug)}
                  onChange={() => setSelected(toggleSection(selected, entry.section.slug))}
                />
                <span>
                  <strong>{entry.section.title}</strong>{" "}
                  <em className="muted">score {entry.score}</em>
                  {entry.needsReview && (
                    <span className="review-badge" title={entry.reviewReason}>
                      <AlertTriangle size={12} /> needs review
                    </span>
                  )}
                </span>
              </label>
              <ul className="reasons">
                {entry.reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      )}

      {/* The full catalog is long and most letters are built from the
          suggestions above it, so it opens only when it is wanted -- and stays
          open on a letter that has not chosen anything yet, because then it is
          the only way forward. */}
      <details className="disclosure advice-catalog" open={chosen.length === 0}>
        <summary>
          All sections
          <span className="disclosure-summary">
            {chosen.length} of {sections.length} chosen
          </span>
        </summary>
        <div className="disclosure-body">
        {grouped.map((group) => (
          <div key={group.topic} className="advice-topic">
            <h5>{group.topic}</h5>
            {group.sections.map((section) => (
              <label key={section.slug} className="checkbox">
                <input
                  type="checkbox"
                  checked={selected.includes(section.slug)}
                  onChange={() => setSelected(toggleSection(selected, section.slug))}
                />
                <span>
                  {section.title}
                  {section.summary && <small className="muted"> &mdash; {section.summary}</small>}
                  {section.needsReview && (
                    <span className="review-badge" title={section.reviewReason}>
                      <AlertTriangle size={12} /> needs review
                    </span>
                  )}
                </span>
              </label>
            ))}
          </div>
        ))}
        </div>
      </details>

      {chosen.length > 0 && (
        <section className="advice-order">
          <h4>Letter order</h4>
          <ol>
            {chosen.map((section, index) => (
              <li key={section.slug}>
                <span>{section.title}</span>
                <span className="order-buttons">
                  <button
                    type="button"
                    className="btn btn-light icon-button"
                    disabled={index === 0}
                    onClick={() => setSelected(moveSection(selected, section.slug, -1))}
                    title="Move up"
                    aria-label={`Move ${section.title} up`}
                  >
                    <ArrowUp size={14} />
                  </button>
                  <button
                    type="button"
                    className="btn btn-light icon-button"
                    disabled={index === chosen.length - 1}
                    onClick={() => setSelected(moveSection(selected, section.slug, 1))}
                    title="Move down"
                    aria-label={`Move ${section.title} down`}
                  >
                    <ArrowDown size={14} />
                  </button>
                </span>
              </li>
            ))}
          </ol>
        </section>
      )}

      {warnings.length > 0 && (
        <section className="advice-warnings">
          <h4>
            <AlertTriangle size={14} /> Read these before sending
          </h4>
          <ul>
            {warnings.map((warning) => (
              <li key={warning.slug}>
                <strong>{warning.title}:</strong> {warning.reason}
              </li>
            ))}
          </ul>
        </section>
      )}

      <details className="disclosure advice-send" open={Boolean(draft)}>
        <summary>
          Addressing
          <span className="disclosure-summary">
            {letterFields.recipientName ? `To ${letterFields.recipientName}` : "No recipient yet"}
          </span>
        </summary>
        <div className="disclosure-body">
        <div className="field-row">
          <label className="field">
            <span>Recipient</span>
            <input className="form-control"
              value={letterFields.recipientName}
              onChange={(event) =>
                setLetterFields({ ...letterFields, recipientName: event.target.value })
              }
            />
          </label>
          <label className="field">
            <span>Date</span>
            <input className="form-control"
              value={letterFields.letterDate}
              onChange={(event) =>
                setLetterFields({ ...letterFields, letterDate: event.target.value })
              }
            />
          </label>
        </div>
        <label className="field">
          <span>Address</span>
          <textarea className="form-control"
            rows={2}
            value={letterFields.recipientAddress}
            onChange={(event) =>
              setLetterFields({ ...letterFields, recipientAddress: event.target.value })
            }
          />
        </label>
        <label className="field">
          <span>File name</span>
          <input className="form-control"
            value={letterFields.filename}
            aria-describedby="advice-filename-help"
            onChange={(event) => {
              setFilenameEdited(true);
              setLetterFields({ ...letterFields, filename: event.target.value });
            }}
          />
          <small className="muted" id="advice-filename-help">Suggested from the date, client, and sections; for example 2026-08-02-client-name-advice-letter-topic.</small>
        </label>
        <label className="field">
          <span>Re:</span>
          <input className="form-control"
            value={letterFields.subject}
            onChange={(event) => setLetterFields({ ...letterFields, subject: event.target.value })}
          />
        </label>
        <div className="button-row compact">
          <button className="btn btn-primary" type="button" onClick={download} disabled={busy || !draft || gapsBlock}>
            <Download size={16} /> Download letter
          </button>
          <LegalServerSaveButton
            onSave={saveToLegalServer}
            busy={savingToLegalServer}
            delivery={delivery}
            bootstrapSave={legalserverSave}
            disabled={busy || !draft || !matter || gapsBlock}
          />
        </div>
        {contactGaps.length > 0 && (
          // This goes to a client. Say what it would go out missing before it
          // leaves, rather than after they read "please call me at: .".
          <div className="warning-panel letter-contact-gaps" role="alert">
            <strong>Your profile is missing what this letter needs:</strong>
            <ul>{contactGaps.map((gap) => <li key={gap}>{gap}</li>)}</ul>
            <p>Add them under Profile in the account menu, or send it as it is.</p>
            <label className="form-check">
              <input className="form-check-input" type="checkbox" checked={sendWithGaps} onChange={(event) => setSendWithGaps(event.target.checked)} />
              <span className="form-check-label">Send it without them</span>
            </label>
          </div>
        )}
        </div>
      </details>

      {draft && (
        <section className="advice-editor-section">
          <h4>Edit the letter</h4>
          <p className="muted">
            {readingGradeLabel(preview?.readability)}
            {pages !== null && ` · about ${pages} page(s)`}
          </p>
          <DraftEditor
            draft={draft}
            busy={busy}
            onChange={handleDraftChange}
            onPersist={persistDraft}
            onRegenerateBlock={redraftBlock}
            onFillMissingField={fillMissingField}
          />
          <DocumentHistoryPanel
            key={`history-${view === "history"}`}
            initiallyOpen={view === "history"}
            draft={draft}
            busy={busy}
            onDraftRestored={(restored) => {
              setActiveDraft(restored);
              setDraftDirty(false);
            }}
          />
        </section>
      )}
    </div>
  );
}

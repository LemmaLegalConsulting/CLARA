import React from "react";
import { AlertTriangle, ClipboardCheck, Loader2, Play, Upload } from "lucide-react";

import LegalServerSaveToggle from "./LegalServerSaveToggle.jsx";
import { previewedFieldRows, saveDefault, triageDeliveryLines } from "./legalServerSave.js";
import { PanelHeading } from "./PanelHeading.jsx";

export function TriagePanel({
  matter,
  rubrics,
  selectedRubricId,
  onSelectRubric,
  assessment,
  history,
  busy,
  manualCaseBusy,
  onRunTriage,
  onCreateManualCase,
  legalserverSave = null,
  legalserverDelivery = null,
  assessmentHref = null,
  onOpenAssessment = null,
}) {
  const [caseSource, setCaseSource] = React.useState("existing");
  const [saveToLegalServer, setSaveToLegalServer] = React.useState(saveDefault(legalserverSave, "triage"));
  const [manualCase, setManualCase] = React.useState({
    clientName: "",
    matterType: "Eviction defense",
    jurisdiction: "Cleveland Municipal Court - Housing Division",
    posture: "",
    notes: "",
  });
  const [manualFiles, setManualFiles] = React.useState([]);

  async function submitManualCase(event) {
    event.preventDefault();
    // Held before the await: React clears currentTarget once the handler yields.
    const form = event.currentTarget;
    const created = await onCreateManualCase?.({ ...manualCase, files: manualFiles });
    if (created) {
      setManualCase({ clientName: "", matterType: "Eviction defense", jurisdiction: "Cleveland Municipal Court - Housing Division", posture: "", notes: "" });
      setManualFiles([]);
      form.reset();
      setCaseSource("existing");
    }
  }

  const activeRubric = rubrics.find((rubric) => String(rubric.id) === String(selectedRubricId)) || rubrics[0];
  // The assessment the page names (or the latest); never another in its place.
  const activeAssessment = assessment;
  const canRun = Boolean(matter && activeRubric && !busy);
  const rubricSummary = activeRubric ? shortRubricSummary(activeRubric) : "";

  return (
    <section className="panel triage-panel">
      <div className="triage-control-panel">
        <PanelHeading title="Triage case" description="Running triage uses AI when available to assess this case against a rubric. Opening a saved assessment uses no AI." />

        <div className="case-source-toggle" role="radiogroup" aria-label="Case source">
          <label className={caseSource === "existing" ? "selected" : ""}>
            <input
              type="radio"
              checked={caseSource === "existing"}
              onChange={() => setCaseSource("existing")}
            />
            <span>Existing case</span>
          </label>
          <label className={caseSource === "upload" ? "selected" : ""}>
            <input
              type="radio"
              checked={caseSource === "upload"}
              onChange={() => setCaseSource("upload")}
            />
            <span>Upload case docs</span>
          </label>
        </div>

        {caseSource === "existing" && matter && (
          <div className="triage-selected-case" aria-label="Selected case">
            <span>Using selected case</span>
            <strong>{matter.client}</strong>
          </div>
        )}

        {caseSource === "existing" && !matter && (
          <div className="triage-missing-info">
            <AlertTriangle size={16} />
            <span>Select a case on the Case screen before running triage.</span>
          </div>
        )}

        {caseSource === "upload" && (
          <form className="manual-case-form triage-upload-panel" onSubmit={submitManualCase}>
            <label className="field">
              <span>Notes</span>
              <textarea className="form-control"
                value={manualCase.notes}
                onChange={(event) => setManualCase((current) => ({ ...current, notes: event.target.value }))}
                rows={5}
              />
            </label>
            <label className="field">
              <span>Documents</span>
              <input
                type="file"
                multiple
                accept=".txt,.md,.csv,.json,.html,.htm,.docx,.pdf,text/*,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                onChange={(event) => setManualFiles(Array.from(event.target.files || []))}
              />
            </label>
            <button className="btn btn-primary full" type="submit" disabled={manualCaseBusy || (!manualCase.notes.trim() && manualFiles.length === 0)}>
              {manualCaseBusy ? <Loader2 className="spin" size={16} /> : <Upload size={16} />} Create intake
            </button>
          </form>
        )}

        <label className="field">
          <span>Rubric standard</span>
          <select className="form-select" value={selectedRubricId || activeRubric?.id || ""} onChange={(event) => onSelectRubric(event.target.value)}>
            {rubrics.map((rubric) => (
              <option key={rubric.id} value={rubric.id}>{rubric.name}</option>
            ))}
          </select>
        </label>
        {rubricSummary && (
          <div className="rubric-summary">
            <strong>{activeRubric.name}</strong>
            <p>{rubricSummary}</p>
          </div>
        )}

        <LegalServerSaveToggle
          kind="triage"
          checked={saveToLegalServer}
          onChange={setSaveToLegalServer}
          bootstrapSave={legalserverSave}
          disabled={busy}
        />

        <button
          className="btn btn-primary full"
          type="button"
          disabled={!canRun}
          onClick={() => onRunTriage?.(activeRubric.id, { saveToLegalServer })}
        >
          {busy ? <Loader2 className="spin" size={16} /> : <Play size={16} />} Run triage · may use AI
        </button>

        <TriageDeliveryReport legalserver={legalserverDelivery} />

        {activeAssessment ? (
          <div className="triage-result-panel">
            <div className="triage-result-heading">
              <ClipboardCheck size={20} />
              <div>
                <p className="eyebrow">Result</p>
                <h2>{triageResultTitle(activeAssessment)}</h2>
              </div>
              <span className={`status-pill ${activeAssessment.priority ? "approved" : "needs_review"}`}>
                {activeAssessment.confidence}
              </span>
            </div>
            <TriageText title="Summary" value={activeAssessment.summary} defaultOpen />
            <TriageText title="Reasoning" value={activeAssessment.reasoning} />
            <TriageList title="Missing details / unanswered questions" items={activeAssessment.missingInformation} important defaultOpen />
            <TriageList title="Matched criteria" items={activeAssessment.matchedCriteria} />
            <TriageEvidence evidence={activeAssessment.evidence} />
          </div>
        ) : null}
        {history?.length > 1 && assessmentHref && (
          <nav className="triage-history" aria-label="Saved assessments">
            <h3>Saved assessments</h3>
            <ul>
              {history.map((item) => (
                <li key={item.id}>
                  <a
                    href={assessmentHref(item.id)}
                    aria-current={activeAssessment?.id === item.id ? "page" : undefined}
                    onClick={(event) => {
                      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                      event.preventDefault();
                      onOpenAssessment?.(item.id);
                    }}
                  >
                    {triageResultTitle(item)} · {item.rubric?.name} · {new Date(item.createdAt).toLocaleString()}
                  </a>
                </li>
              ))}
            </ul>
          </nav>
        )}
        {!activeAssessment && (
          <div className="empty-state compact-empty">
            <strong className="empty-state-title">No triage result yet</strong>
            <p>Choose a rubric, then run triage.</p>
          </div>
        )}
      </div>
    </section>
  );
}

/**
 * What the last triage run sent to LegalServer: the case note, and the case
 * properties the field map would set. While the map is in dry-run mode the
 * fields are listed rather than written, which is how an office checks the
 * mapping before it starts changing case files.
 */
function TriageDeliveryReport({ legalserver }) {
  const lines = triageDeliveryLines(legalserver);
  if (!lines.length) return null;
  return (
    <div className="legalserver-delivery-report">
      {lines.map((line) => (
        <div key={line.key}>
          <p className={`legalserver-save-result ${line.tone}`} role="status">{line.message}</p>
          {previewedFieldRows({ fields: line.fields }).length > 0 && (
            <dl className="legalserver-field-preview">
              {previewedFieldRows({ fields: line.fields }).map((row) => (
                <div key={row.name}>
                  <dt>{row.name}</dt>
                  <dd>{row.value}</dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      ))}
    </div>
  );
}

function shortRubricSummary(rubric) {
  if (rubric.description) return rubric.description;
  const criteria = rubric.criteria || [];
  if (criteria.length) return criteria.slice(0, 2).join(" ");
  return "";
}

function triageResultTitle(assessment) {
  const label = String(assessment?.priorityLabel || "").trim();
  if (!label || label === "needs_review") {
    return assessment?.priority ? "Priority for full representation" : "Needs review";
  }
  return label
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function displayLines(value) {
  if (Array.isArray(value)) return value.map((item) => String(item).replace(/^[-*]\s*/, "").trim()).filter(Boolean);
  if (!value) return [];
  const text = String(value).trim();
  if (!text) return [];
  if (text.startsWith("[") && text.endsWith("]")) {
    try {
      const normalized = text.replaceAll("'", "\"");
      const parsed = JSON.parse(normalized);
      if (Array.isArray(parsed)) return displayLines(parsed);
    } catch {
      // Fall through to line cleanup.
    }
  }
  return text
    .split(/\r?\n/)
    .map((line) => line.replace(/^[-*]\s*/, "").trim())
    .filter(Boolean);
}

function TriageText({ title, value, defaultOpen = false }) {
  const lines = displayLines(value);
  if (!lines.length) return null;
  return (
    <details className="triage-accordion" open={defaultOpen}>
      <summary>{title}</summary>
      {lines.length > 1 ? (
        <ul>
          {lines.map((line, index) => <li key={`${title}-${index}`}>{line}</li>)}
        </ul>
      ) : (
        <p>{lines[0]}</p>
      )}
    </details>
  );
}

function TriageList({ title, items, important = false, defaultOpen = false }) {
  if (!items?.length) return null;
  return (
    <details className={`triage-accordion ${important ? "important" : ""}`} open={defaultOpen}>
      <summary>{title}</summary>
      <ul>
        {items.map((item, index) => <li key={`${title}-${index}`}>{String(item).replace(/^[-*]\s*/, "")}</li>)}
      </ul>
    </details>
  );
}

function TriageEvidence({ evidence }) {
  if (!evidence?.length) return null;
  return (
    <details className="triage-accordion">
      <summary>Evidence</summary>
      <div className="triage-evidence-list">
        {evidence.map((item, index) => (
          <div className="triage-evidence" key={`evidence-${index}`}>
            <span>{item.label || "Evidence"}</span>
            <p>{item.excerpt || String(item)}</p>
          </div>
        ))}
      </div>
    </details>
  );
}

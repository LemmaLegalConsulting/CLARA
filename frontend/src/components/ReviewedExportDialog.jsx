import React, { useRef, useState } from "react";

import { useModalDismiss } from "../hooks/useModalDismiss.js";

export function ReviewedExportDialog({ onCancel, onConfirm, saveToLegalServer = false, needsSave, conflict }) {
  const dialog = useRef(null);
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  const dismiss = React.useCallback(() => {
    if (!submitting.current) onCancel();
  }, [onCancel]);
  useModalDismiss(dialog, dismiss);

  async function submit() {
    if (!confirmed || conflict || submitting.current) return;
    submitting.current = true;
    setPending(true);
    setError("");
    try {
      await onConfirm();
    } catch (err) {
      setError(err.message || "The download failed. Try again.");
    } finally {
      submitting.current = false;
      setPending(false);
    }
  }
  return (
    <div className="modal-backdrop" role="presentation">
      <div
        className="profile-modal"
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="reviewed-export-title"
        aria-describedby="reviewed-export-help"
      >
        <h4 id="reviewed-export-title">Export reviewed copy</h4>
        <p id="reviewed-export-help">The Word file includes a review ID. CLARA removes the draft warning and AI log without calling AI. {saveToLegalServer
          ? "Any AI suggestions and edits are saved in a separate LegalServer case note."
          : "The AI log stays in CLARA."}</p>
        <label className="d-flex gap-2 align-items-start mb-3">
          <input type="checkbox" disabled={pending || conflict} checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
          I reviewed this version and checked its facts and citations.
        </label>
        {(error || conflict) && <p role="alert">{conflict ? "Another version was saved. Close this dialog and resolve the conflict before reviewing again." : error}</p>}
        <div className="button-row">
          <button type="button" className="btn btn-light" disabled={pending} onClick={dismiss}>Cancel</button>
          <button type="button" className="btn btn-primary" disabled={!confirmed || pending || conflict} onClick={submit}>
            {pending ? "Preparing Word file…" : needsSave ? "Save and download Word file" : "Download Word file"}
          </button>
        </div>
      </div>
    </div>
  );
}

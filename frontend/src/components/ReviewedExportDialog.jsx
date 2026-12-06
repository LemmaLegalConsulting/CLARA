import React, { useRef, useState } from "react";

import { useModalDismiss } from "../hooks/useModalDismiss.js";

export function ReviewedExportDialog({ onCancel, onConfirm, saveToLegalServer = false }) {
  const dialog = useRef(null);
  const [confirmed, setConfirmed] = useState(false);
  useModalDismiss(dialog, onCancel);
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
        <p id="reviewed-export-help">The Word file keeps a CLARA review ID, not the draft mark or AI log. {saveToLegalServer
          ? "Any AI suggestions and edits are saved in a separate LegalServer case note."
          : "The AI log stays in CLARA."}</p>
        <label className="d-flex gap-2 align-items-start mb-3">
          <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
          I reviewed this version and checked its facts and citations.
        </label>
        <div className="button-row">
          <button type="button" className="btn btn-light" onClick={onCancel}>Cancel</button>
          <button type="button" className="btn btn-primary" disabled={!confirmed} onClick={onConfirm}>Download reviewed Word file</button>
        </div>
      </div>
    </div>
  );
}

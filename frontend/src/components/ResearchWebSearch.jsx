import React, { useEffect, useId, useState } from "react";

import { api } from "../api/client.js";

export function ResearchWebSearch() {
  const labelId = useId();
  const helpId = useId();
  const [settings, setSettings] = useState(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [sources, setSources] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    api.researchWebStatus()
      .then((response) => { if (active) setSettings(response); })
      .catch(() => {}); // The corpus does not depend on the optional tool.
    return () => { active = false; };
  }, []);

  async function submit(event) {
    event.preventDefault();
    if (busy || !query.trim()) return;
    setBusy(true);
    setError("");
    setSources(null);
    try {
      const response = await api.researchWeb(query.trim());
      setSources(response.sources);
    } catch (err) {
      setError(err.message || "Public web search could not run.");
    } finally {
      setBusy(false);
    }
  }

  if (!settings?.available) return null;

  return (
    <details className="disclosure">
      <summary>Search the public web</summary>
      <div className="disclosure-body">
        <form onSubmit={submit}>
          <label className="field" htmlFor={labelId}>Public legal question</label>
          <input id={labelId} className="form-control" value={query}
            maxLength={settings.maxQueryLength} aria-describedby={helpId}
            onChange={(event) => setQuery(event.target.value)} />
          <p id={helpId} className="field-help">
            Ask a general legal question. This goes to an external search provider; leave out all case details.
          </p>
          <button className="btn btn-light" type="submit" disabled={busy || !query.trim()}>Find public sources</button>
        </form>
        <div role="status">
          {busy && "Searching public sources…"}
          {sources && (sources.length
            ? `${sources.length} public ${sources.length === 1 ? "source" : "sources"}. Open the originals to verify.`
            : "No sources found on the reviewed public sites.")}
        </div>
        {error && <p role="alert">{error}</p>}
        {!!sources?.length && <ul aria-label="Public web sources">
          {sources.map((source) => <li key={source.url}>
            <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a>
            {" · "}{source.trustLabel}
          </li>)}
        </ul>}
      </div>
    </details>
  );
}

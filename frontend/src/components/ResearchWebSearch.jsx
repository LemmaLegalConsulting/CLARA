import React, { useEffect, useId, useState } from "react";

import { api } from "../api/client.js";

export function ResearchWebSearch() {
  const labelId = useId();
  const helpId = useId();
  const [settings, setSettings] = useState(null);
  const [topic, setTopic] = useState("");
  const [citation, setCitation] = useState("");
  const query = topic === "citation" ? citation.trim() : topic;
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
          <label className="field" htmlFor={labelId}>Public legal topic</label>
          <select id={labelId} className="form-control" value={topic} aria-describedby={helpId}
            onChange={(event) => setTopic(event.target.value)}>
            <option value="">Choose a topic</option>
            {settings.topics.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
            <option value="citation">Look up a statute or rule</option>
          </select>
          {topic === "citation" && <label className="field">
            Public citation
            <input className="form-control" value={citation} maxLength={settings.maxCitationLength}
              placeholder="R.C. 5321.04" onChange={(event) => setCitation(event.target.value)} />
          </label>}
          <p id={helpId} className="field-help">Searches public sources only. Case details stay in CLARA.</p>
          <button className="btn btn-light" type="submit" disabled={busy || !query}>Find public sources</button>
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

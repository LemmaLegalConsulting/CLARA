import React, { useMemo, useRef, useState } from "react";
import { $createParagraphNode, $createTextNode, $getRoot, FORMAT_TEXT_COMMAND } from "lexical";
import { AlertCircle, Bold, ExternalLink, Italic, MoreVertical, Plus, Save, Sparkles, Underline, X } from "lucide-react";
import { LexicalComposer } from "@lexical/react/LexicalComposer";
import { ContentEditable } from "@lexical/react/LexicalContentEditable";
import { LexicalErrorBoundary } from "@lexical/react/LexicalErrorBoundary";
import { HistoryPlugin } from "@lexical/react/LexicalHistoryPlugin";
import { OnChangePlugin } from "@lexical/react/LexicalOnChangePlugin";
import { RichTextPlugin } from "@lexical/react/LexicalRichTextPlugin";
import { useLexicalComposerContext } from "@lexical/react/LexicalComposerContext";
import { useModalDismiss } from "../hooks/useModalDismiss.js";

import { paragraphChoices } from "../state/paragraphReview.js";

function cleanBody(body = "") {
  return body.replace(/<br\s*\/?>/gi, "\n");
}

function fieldKeyForLabel(label) {
  return label.toLowerCase().trim().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

function replaceMissingValue(text, label, fieldKey, value) {
  const bracket = `[${label}]`;
  const expression = new RegExp(`\\{\\{\\s*fields\\.${fieldKey}\\s*\\}\\}`, "g");
  return (text || "").split(bracket).join(value).replace(expression, value);
}

function replaceMissingValueInEditorState(state, label, fieldKey, value) {
  if (!state || typeof state !== "object") return state;
  const next = JSON.parse(JSON.stringify(state));
  function visit(node) {
    if (!node || typeof node !== "object") return;
    if (node.type === "text") {
      node.text = replaceMissingValue(node.text, label, fieldKey, value);
    }
    (node.children || []).forEach(visit);
  }
  visit(next.root);
  return next;
}

function loadPlainText(body) {
  return () => {
    const root = $getRoot();
    root.clear();
    const paragraphs = cleanBody(body).split(/\n{2,}|\n/).filter(Boolean);
    (paragraphs.length ? paragraphs : [""]).forEach((paragraphText) => {
      const paragraph = $createParagraphNode();
      paragraph.append($createTextNode(paragraphText));
      root.append(paragraph);
    });
  };
}

function BlockToolbar() {
  const [editor] = useLexicalComposerContext();
  return (
    <div className="block-toolbar" aria-label="Formatting">
      {[
        ["bold", Bold, "Bold"],
        ["italic", Italic, "Italic"],
        ["underline", Underline, "Underline"],
      ].map(([format, Icon, label]) => (
        <button
          className="btn btn-light icon-button"
          key={format}
          title={label}
          aria-label={label}
          type="button"
          onClick={() => editor.dispatchCommand(FORMAT_TEXT_COMMAND, format)}
        >
          <Icon size={15} />
        </button>
      ))}
    </div>
  );
}

function citationLabel(source) {
  if (!source) return "";
  if (typeof source === "string") return source;
  return source.citation || source.title || source.sourceLabel || source.source || "";
}

function sourcePreview(source) {
  if (!source || typeof source === "string") return { label: source || "", snippet: "", url: "" };
  return {
    label: citationLabel(source),
    title: source.title || citationLabel(source),
    snippet: source.snippet || source.sourceExcerpt || source.metadata?.snippet || "",
    url: source.url || "",
    sourceLabel: source.sourceLabel || source.source || "",
  };
}

function supportMap(block) {
  const map = new Map();
  (block.sources || []).forEach((source) => {
    const preview = sourcePreview(source);
    if (preview.label) map.set(preview.label, preview);
  });
  return map;
}

function supportingReasons(block) {
  const map = supportMap(block);
  const lines = cleanBody(block.body).split(/\n+/).map((line) => line.trim()).filter(Boolean);
  const citedLines = lines.flatMap((line) => {
    const labels = [...line.matchAll(/\[([^\]]+)\]/g)].map((match) => match[1]);
    const citations = labels.map((label) => map.get(label)).filter(Boolean);
    if (!citations.length) return [];
    return [{
      reason: line.replace(/\s*\[[^\]]+\]/g, "").replace(/^\d+\.\s*/, ""),
      citations,
    }];
  });
  if (citedLines.length) return citedLines;
  return [...map.values()].map((preview) => ({ reason: "Block support", citations: [preview] }));
}

const KNOWN_CITATION_BRACKET_RE = /^\d+\s+[A-Z][A-Za-z.]+\s+\d+$/;

function extractMissingPlaceholders(sections) {
  const seen = new Map();
  sections.forEach((section) => {
    const map = supportMap(section);
    const matches = [...(section.body || "").matchAll(/\[([^\]\n]{2,80})\]/g)];
    matches.forEach((match) => {
      const label = match[1];
      if (map.has(label) || KNOWN_CITATION_BRACKET_RE.test(label)) return;
      if (!seen.has(label)) seen.set(label, { label, blockKeys: [] });
      const entry = seen.get(label);
      if (!entry.blockKeys.includes(section.key)) entry.blockKeys.push(section.key);
    });
  });
  return [...seen.values()];
}

function plainTextFromSections(sections) {
  return sections.map((section) => `${section.label.toUpperCase()}\n${cleanBody(section.body || "")}`).join("\n\n");
}

function sectionsFromDraft(draft) {
  if (draft?.sections?.length) return draft.sections.map((section) => ({ ...section, body: cleanBody(section.body) }));
  if (!draft?.plainText) return [];
  return draft.plainText.split(/\n{2,}/).map((body, index) => ({
    key: `block-${index + 1}`,
    label: `Block ${index + 1}`,
    body: cleanBody(body),
    sources: [],
    origin: "template",
    format: { style: "plain", headingNumbering: "none" },
  }));
}

function nextFormat(section, patch) {
  return { ...(section.format || { style: "plain", headingNumbering: "none" }), ...patch };
}

function newBlockKey() {
  if (globalThis.crypto?.randomUUID) return `custom-${globalThis.crypto.randomUUID()}`;
  return `custom-${Date.now()}`;
}

function DraftBlock({ block, blockState, disabled, onBlockChange, onFormatChange, onOpenRefine, onPreviewCitation, onAskClara }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [missingAnswers, setMissingAnswers] = useState({});
  const format = block.format || {};
  const initialConfig = useMemo(() => ({
    namespace: `DraftBlock-${block.key}`,
    editorState: blockState ? JSON.stringify(blockState) : loadPlainText(block.body || ""),
    theme: {
      paragraph: "editor-paragraph",
      text: {
        bold: "editor-text-bold",
        italic: "editor-text-italic",
        underline: "editor-text-underline",
      },
    },
    onError(error) {
      throw error;
    },
  }), [block.body, block.key, blockState]);

  const [paragraphIndex, setParagraphIndex] = useState(0);
  const paragraphs = paragraphChoices(block.body);
  const selectedIndex = Math.min(paragraphIndex, paragraphs.length - 1);
  const reasons = supportingReasons(block);
  const className = [
    "draft-block",
    format.style === "numbered" ? "numbered-block" : "",
    format.headingNumbering === "roman" ? "roman-heading-block" : "",
    format.restartNumbering ? "restart-numbering" : "",
  ].filter(Boolean).join(" ");

  return (
    <section className={className}>
      <div className="draft-block-header">
        <h4>{block.label}</h4>
        <div className="block-header-actions">
          {onAskClara && paragraphs.length > 0 && (
            <>
              {paragraphs.length > 1 && (
                <select aria-label={`Paragraph to review in ${block.label}`} value={selectedIndex} onChange={(event) => setParagraphIndex(Number(event.target.value))}>
                  {paragraphs.map((text, index) => <option value={index} key={index}>{index + 1}. {text.substring(0, 60)}</option>)}
                </select>
              )}
              <button type="button" className="btn btn-light" disabled={disabled} onClick={() => onAskClara(block.key, selectedIndex)}>Ask CLARA</button>
            </>
          )}
          {block.origin === "ai" && (
            <small>AI drafting step · model or fallback text</small>
          )}
          {block.aiLatitude !== "locked" && (
            <button className="btn btn-light" type="button" disabled={disabled} onClick={() => { setMenuOpen(false); onOpenRefine(block); }}>
              <Sparkles size={14} aria-hidden="true" /> Refine with AI
            </button>
          )}
          {block.aiLatitude === "locked" && (
            <span className="ai-badge locked-badge" title="Maintained template wording. You can still edit it; the AI will not rewrite it.">
              Template wording
            </span>
          )}
          <button className="btn btn-light icon-button" title="Actions" aria-label="Section actions" aria-expanded={menuOpen} type="button" onClick={() => setMenuOpen((value) => !value)}>
            <MoreVertical size={16} />
          </button>
          {menuOpen && (
            <div className="block-menu">
              <button className="dropdown-item" type="button" onClick={() => onFormatChange(block.key, nextFormat(block, { style: format.style === "numbered" ? "plain" : "numbered" }))}>
                {format.style === "numbered" ? "Use plain paragraphs" : "Number paragraphs"}
              </button>
              <button className="dropdown-item" type="button" onClick={() => onFormatChange(block.key, nextFormat(block, { restartNumbering: !format.restartNumbering, style: "numbered" }))}>
                {format.restartNumbering ? "Continue numbering" : "Restart numbering here"}
              </button>
              <button className="dropdown-item" type="button" onClick={() => onFormatChange(block.key, nextFormat(block, { headingNumbering: format.headingNumbering === "roman" ? "none" : "roman" }))}>
                {format.headingNumbering === "roman" ? "Remove roman heading" : "Roman heading"}
              </button>
            </div>
          )}
        </div>
      </div>

      {(block.missingInformation || []).length > 0 && (
        <div className="warning-panel block-missing-info">
          {(block.missingInformation || []).map((item, index) => (
            <div key={`${item.question}-${index}`} className="missing-info-item">
              <label htmlFor={`answer-${block.key}-${index}`}>{item.question}</label>
              <input className="form-control"
                id={`answer-${block.key}-${index}`}
                value={missingAnswers[index] || ""}
                onChange={(event) => setMissingAnswers((current) => ({ ...current, [index]: event.target.value }))}
              />
              <button
                className="btn btn-light"
                type="button"
                disabled={disabled || !missingAnswers[index]?.trim()}
                onClick={() => onOpenRefine({
                  ...block,
                  pendingInstruction: `Use this missing information answer when refining the block. ${item.question} Answer: ${missingAnswers[index]}`,
                })}
              >
                Review answer for AI refinement
              </button>
            </div>
          ))}
        </div>
      )}

      <LexicalComposer initialConfig={initialConfig}>
        <BlockToolbar />
        <div className="block-editor-shell">
          <RichTextPlugin
            contentEditable={<ContentEditable className="block-editor-input" aria-label={block.label} />}
            ErrorBoundary={LexicalErrorBoundary}
          />
        </div>
        <HistoryPlugin />
        <OnChangePlugin
          onChange={(editorState) => {
            editorState.read(() => {
              onBlockChange(block.key, cleanBody($getRoot().getTextContent()), editorState.toJSON());
            });
          }}
        />
      </LexicalComposer>

      {reasons.length > 0 && (
        <div className="reason-support-list">
          {reasons.map((item, index) => (
            <div className="reason-support" key={`${item.reason}-${index}`}>
              <span>{item.reason}</span>
              <div className="citation-list">
                {item.citations.map((citation) => (
                  <button
                    className="citation-chip"
                    key={citation.label}
                    type="button"
                    onClick={() => onPreviewCitation(citation)}
                  >
                    {citation.label}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function RefineModal({ block, disabled, onClose, onSubmit }) {
  const [instruction, setInstruction] = useState(block?.pendingInstruction || "");
  const dialogRef = useRef(null);
  useModalDismiss(dialogRef, onClose, { active: Boolean(block) });
  React.useEffect(() => {
    setInstruction(block?.pendingInstruction || "");
  }, [block]);
  if (!block) return null;
  return (
    <div className="modal-backdrop" role="presentation">
      <div className="editor-modal" ref={dialogRef} role="dialog" aria-modal="true" aria-label="Refine section">
        <div className="modal-heading">
          <h4>Refine {block.label}</h4>
          <button className="btn btn-light icon-button" type="button" onClick={onClose} title="Close" aria-label="Close"><X size={16} /></button>
        </div>
        <label htmlFor="refine-instructions">Instructions for AI refinement</label>
        <textarea id="refine-instructions" className="form-control"
          value={instruction}
          onChange={(event) => setInstruction(event.target.value)}
        />
        <div className="button-row step-actions">
          <button className="btn btn-light" type="button" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" disabled={disabled} type="button" onClick={() => onSubmit(block.key, instruction)}>
            <Sparkles size={16} /> Refine with AI
          </button>
        </div>
      </div>
    </div>
  );
}

function MissingFieldModal({ placeholder, disabled, onClose, onSubmit }) {
  const [value, setValue] = useState("");
  const dialogRef = useRef(null);
  useModalDismiss(dialogRef, onClose, { active: Boolean(placeholder) });
  React.useEffect(() => {
    setValue("");
  }, [placeholder]);
  if (!placeholder) return null;
  return (
    <div className="modal-backdrop" role="presentation">
      <div className="editor-modal" ref={dialogRef} role="dialog" aria-modal="true" aria-label={`Fill in ${placeholder.label}`}>
        <div className="modal-heading">
          <h4>Fill in: {placeholder.label}</h4>
          <button className="btn btn-light icon-button" type="button" onClick={onClose} title="Close" aria-label="Close"><X size={16} /></button>
        </div>
        <input
          className="form-control"
          autoFocus
          value={value}
          onChange={(event) => setValue(event.target.value)}
          aria-label={placeholder.label}
          aria-describedby="missing-field-help"
          onKeyDown={(event) => {
            if (event.key === "Enter" && value.trim()) onSubmit(placeholder.label, value.trim());
          }}
        />
        <p className="muted missing-field-modal-note" id="missing-field-help">
          No deterministic value was found in this case record. Verify this value from the
          source document or enter it yourself; it will be recorded as a human edit.
        </p>
        <div className="button-row step-actions">
          <button className="btn btn-light" type="button" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" disabled={disabled || !value.trim()} type="button" onClick={() => onSubmit(placeholder.label, value.trim())}>
            Fill in every occurrence
          </button>
        </div>
      </div>
    </div>
  );
}

function CitationPreview({ citation, onClose }) {
  if (!citation) return null;
  return (
    <aside className="citation-preview" aria-label="Citation preview">
      <div className="modal-heading">
        <div>
          <span className="block-kicker">{citation.sourceLabel || "Support"}</span>
          <h4>{citation.title || citation.label}</h4>
        </div>
        <button className="btn btn-light icon-button" type="button" onClick={onClose} title="Close" aria-label="Close citation preview"><X size={16} /></button>
      </div>
      <p>{citation.snippet || "No preview text is available for this citation yet."}</p>
      {citation.url && (
        <a className="btn btn-light link-button" href={citation.url} target="_blank" rel="noreferrer">
          <ExternalLink size={16} /> Open source
        </a>
      )}
    </aside>
  );
}

export function DraftEditor({ draft, busy, onChange, onPersist, onRegenerateBlock, onFillMissingField, onAskClara }) {
  const sections = sectionsFromDraft(draft);
  const blockStates = draft?.editorState?.blocks || {};
  const [refineBlock, setRefineBlock] = useState(null);
  const [citationPreview, setCitationPreview] = useState(null);
  const [missingFieldPrompt, setMissingFieldPrompt] = useState(null);
  const missingPlaceholders = useMemo(() => extractMissingPlaceholders(sections), [sections]);

  function updateSections(nextSections, nextBlockStates = blockStates) {
    onChange(nextSections, plainTextFromSections(nextSections), {
      format: "lexical_blocks",
      blocks: nextBlockStates,
    });
  }

  function fillPlaceholder(label, value) {
    const fieldKey = fieldKeyForLabel(label);
    const nextSections = sections.map((section) => ({
      ...section,
      body: replaceMissingValue(section.body, label, fieldKey, value),
    }));
    const nextBlockStates = Object.fromEntries(
      Object.entries(blockStates).map(([key, state]) => [
        key,
        replaceMissingValueInEditorState(state, label, fieldKey, value),
      ]),
    );
    updateSections(nextSections, nextBlockStates);
    onFillMissingField?.(fieldKey, value, nextSections, plainTextFromSections(nextSections), {
      format: "lexical_blocks",
      blocks: nextBlockStates,
    });
    setMissingFieldPrompt(null);
  }

  function handleBlockChange(blockKey, body, editorState) {
    const nextSections = sections.map((section) => (
      section.key === blockKey ? { ...section, body: cleanBody(body) } : section
    ));
    updateSections(nextSections, { ...blockStates, [blockKey]: editorState });
  }

  function handleFormatChange(blockKey, format) {
    updateSections(sections.map((section) => (
      section.key === blockKey ? { ...section, format } : section
    )));
  }

  function addSection() {
    const nextIndex = sections.length + 1;
    const nextSection = {
      key: newBlockKey(),
      label: `New section ${nextIndex}`,
      body: "New section text.",
      sources: [],
      origin: "template",
      blockType: "argument",
      format: { style: "plain", headingNumbering: "none" },
    };
    updateSections([...sections, nextSection]);
  }

  async function submitRefine(blockKey, instruction) {
    await onRegenerateBlock(blockKey, instruction);
    setRefineBlock(null);
  }

  if (!draft) {
    return (
      <div className="draft-editor-empty">
        <p>Generate a draft to begin editing.</p>
      </div>
    );
  }

  return (
    <div className="draft-editor-layout">
      <div className="draft-editor">
        <div className="draft-editor-topline">
          <div><strong>{draft.title}</strong><p className="field-help">Typing and saving edits use no AI.</p></div>
          <div className="button-row compact">
            <button className="btn btn-light" disabled={busy} type="button" onClick={addSection}>
              <Plus size={16} /> Add section
            </button>
            <button className="btn btn-light" disabled={busy} type="button" onClick={onPersist}>
              <Save size={16} /> Save
            </button>
          </div>
        </div>
        {missingPlaceholders.length > 0 && (
          <div className="missing-field-bar">
            <span className="missing-field-bar-label"><AlertCircle size={14} /> Not found in this case record — fill/check before filing:</span>
            {missingPlaceholders.map((item) => (
              <button
                key={item.label}
                type="button"
                className="missing-field-pill"
                disabled={busy}
                onClick={() => setMissingFieldPrompt(item)}
              >
                Missing: {item.label}
              </button>
            ))}
          </div>
        )}
        <div className="draft-blocks">
          {sections.map((section) => (
            <DraftBlock
              key={`${draft.id}-${draft.updatedAt}-${section.key}`}
              block={section}
              blockState={blockStates[section.key]}
              disabled={busy}
              onBlockChange={handleBlockChange}
              onFormatChange={handleFormatChange}
              onAskClara={onAskClara}
              onOpenRefine={setRefineBlock}
              onPreviewCitation={setCitationPreview}
            />
          ))}
        </div>
      </div>
      <CitationPreview citation={citationPreview} onClose={() => setCitationPreview(null)} />
      <RefineModal
        block={refineBlock}
        disabled={busy}
        onClose={() => setRefineBlock(null)}
        onSubmit={submitRefine}
      />
      <MissingFieldModal
        placeholder={missingFieldPrompt}
        disabled={busy}
        onClose={() => setMissingFieldPrompt(null)}
        onSubmit={fillPlaceholder}
      />
    </div>
  );
}

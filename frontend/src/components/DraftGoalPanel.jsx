import React from "react";
import { FileText, Layers3, Loader2, Sparkles } from "lucide-react";

import { isTemplateChosen, templateChoices } from "./templateChoices.js";
import { PanelHeading } from "./PanelHeading.jsx";

export function DraftGoalPanel({
  goal,
  onGoalChange,
  planningMode,
  onPlanningModeChange,
  allowMultiple,
  onAllowMultipleChange,
  selectedTemplateId,
  onTemplateChange,
  templates,
  matter,
  busy,
  onMakePlan,
  onFillTemplate,
  goalSuggestions = [],
  goalSuggestionGuidance = "",
  goalSuggestionsBusy = false,
  selectedGoalSuggestionId = "",
  onSuggestGoals,
  onSelectGoalSuggestion,
}) {
  const selectedTemplate = templates.find((template) => template.id === Number(selectedTemplateId));
  const canMakePlan = Boolean(matter) && (planningMode === "known" ? isTemplateChosen(selectedTemplateId) : Boolean(goal.trim()));

  return (
    <section className="panel">
      <PanelHeading eyebrow="Drafting goal" title="What do you want to file or accomplish?" description="Planning can use AI to suggest facts and answer template questions. To enter your own answers and export directly, choose Fill template without AI." />
      <label className="field">
        <span>{planningMode === "known" ? "Goal or extra instructions" : "Goal"}</span>
        <textarea
          className="form-control"
          value={goal}
          onChange={(event) => onGoalChange(event.target.value)}
          aria-describedby="draft-goal-help"
          rows={5}
        />
      </label>
      <p className="field-help" id="draft-goal-help">{planningMode === "known" && selectedTemplate ? `Optional. The plan will use ${selectedTemplate.title}.` : "Describe what you want the filing to accomplish."}</p>
      <div className="button-row compact goal-suggest-actions">
        <button
          className="btn btn-light goal-suggest-button"
          type="button"
          disabled={busy || goalSuggestionsBusy || !matter}
          onClick={onSuggestGoals}
        >
          {goalSuggestionsBusy ? <Loader2 className="spin" size={16} /> : <Sparkles size={16} />}
          Suggest goals from case facts · may use AI
        </button>
      </div>
      {goalSuggestions?.length > 0 && (
        <div className="goal-suggestion-list">
          {goalSuggestionGuidance && <p className="muted">{goalSuggestionGuidance}</p>}
          {goalSuggestions.map((suggestion) => (
            <article
              key={suggestion.id}
              className={`goal-suggestion-card ${selectedGoalSuggestionId === suggestion.id ? "selected" : ""}`}
            >
              <div>
                <strong>{suggestion.title}</strong>
                <p>{suggestion.goal}</p>
                {suggestion.reason && <small>{suggestion.reason}</small>}
              </div>
              <button
                className="btn btn-light"
                type="button"
                onClick={() => onSelectGoalSuggestion(suggestion)}
              >
                Use and edit
              </button>
            </article>
          ))}
        </div>
      )}
      <div className="draft-mode-switch">
        <button className={planningMode === "suggest" ? "selected" : ""} type="button" onClick={() => onPlanningModeChange("suggest")}>
          <FileText size={16} /> Match templates to my goal
        </button>
        <button className={planningMode === "known" ? "selected" : ""} type="button" onClick={() => onPlanningModeChange("known")}>
          <Layers3 size={16} /> I already know the template
        </button>
      </div>
      {planningMode === "known" && (
        <label className="field">
          <span>Template</span>
          <select className="form-select" value={selectedTemplateId || ""} onChange={(event) => onTemplateChange(event.target.value)}>
            {templateChoices(templates, { excludeShells: true }).map((choice) => (
              <option key={choice.value || "placeholder"} value={choice.value}>{choice.label}</option>
            ))}
          </select>
        </label>
      )}
      <label className="checkbox-row">
        <input type="checkbox" checked={allowMultiple} onChange={(event) => onAllowMultipleChange(event.target.checked)} />
        <span>Create multiple simple documents if useful</span>
      </label>
      <div className="button-row step-actions">
        <button className="btn btn-primary" type="button" disabled={busy || !canMakePlan} onClick={onMakePlan}>
          {busy ? <Loader2 className="spin" size={16} /> : <FileText size={16} />} Make plan · may use AI
        </button>
        <button className="btn btn-light" type="button" disabled={!matter} onClick={onFillTemplate}>Fill template without AI</button>
      </div>
    </section>
  );
}

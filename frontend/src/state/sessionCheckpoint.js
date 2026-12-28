// What of a saved drafting session is unsaved on screen, and what to send.
//
// The comparison is between two workspace snapshots built the same way -- one
// from the session as the server last returned it, one from what is on screen
// -- so a field the server never recorded cannot look "changed" just because
// the two sides spell its absence differently.

import { hydrateSavedSession } from "./resumeWorkspace.js";

// The workspace fields a checkpoint saves, as the server's API names them.
export function checkpointFromWorkspace(ws) {
  return {
    goal: ws.draftGoal || "",
    instructions: ws.instructions || ws.draftGoal || "",
    selectedFactIds: [...(ws.selectedFactIds || [])],
    selectedCuratedFacts: [...(ws.selectedCuratedFacts || [])],
    selectedSourceResults: [...(ws.sourceResults || [])],
    selectedBlockKeys: [...(ws.selectedBlockKeys || [])],
    selectedTemplateIds: ws.planningMode === "known" && ws.selectedTemplateId ? [Number(ws.selectedTemplateId)] : [],
    templateData: { ...(ws.templateData || {}) },
    authorProfile: { ...(ws.authorProfile || {}) },
    workflowOptions: {
      planningMode: ws.planningMode || "suggest",
      allowMultipleDocuments: Boolean(ws.allowMultipleDocuments),
      clarifyMissingFactsBeforeDraft: ws.clarifyMissingFactsBeforeDraft !== false,
    },
  };
}

// Fields the advocate edits directly on a saved session's screens. Others --
// instructions rebuilt from the goal, block keys recomputed from facts -- are
// saved with a checkpoint but do not by themselves make a session "unsaved".
const TRACKED = ["goal", "selectedFactIds", "selectedCuratedFacts", "selectedSourceResults", "selectedTemplateIds", "templateData", "authorProfile", "workflowOptions"];

const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

// Restoring a partial profile adds blank form fields. Their presence/order is
// not an edit; changing or clearing a filled field is.
function comparableAuthor(profile) {
  return Object.fromEntries(Object.entries(profile || {})
    .filter(([, value]) => value != null && value !== "" && !(typeof value === "object" && Object.keys(value).length === 0))
    .sort(([left], [right]) => left.localeCompare(right)));
}

// A legacy or partial saved author profile inherits the same signed-in defaults
// the form displays. It must not look dirty just because the defaults are
// nonempty (for example, the signoff). Explicit saved blanks still override.
export function authorProfileForSavedSession(savedProfile, defaultAuthorProfile = {}) {
  return { ...defaultAuthorProfile, ...(savedProfile || {}) };
}

export function sessionChanges(session, ws, { defaultTemplateId = null, defaultAuthorProfile = {} } = {}) {
  if (!session) return [];
  const snapshot = hydrateSavedSession(session, { defaultTemplateId });
  const saved = checkpointFromWorkspace({
    ...snapshot,
    authorProfile: authorProfileForSavedSession(snapshot.authorProfile, defaultAuthorProfile),
  });
  const current = checkpointFromWorkspace(ws);
  return TRACKED.filter((field) => field === "authorProfile"
    ? !same(comparableAuthor(saved[field]), comparableAuthor(current[field]))
    : !same(saved[field], current[field]));
}

function normalizedPlan(plan) {
  return plan && Object.keys(plan).length ? plan : null;
}

export function planChanged(session, draftPlan) {
  if (!session) return false;
  return !same(normalizedPlan(session.draftPlan), normalizedPlan(draftPlan));
}

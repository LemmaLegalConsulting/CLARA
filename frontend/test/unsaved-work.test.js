import assert from "node:assert/strict";
import test from "node:test";

import { authorProfileForSavedSession, checkpointFromWorkspace, planChanged, sessionChanges } from "../src/state/sessionCheckpoint.js";
import { hydrateSavedSession } from "../src/state/resumeWorkspace.js";
import { leavesSavedWork, saveStatus } from "../src/state/unsavedGuard.js";

const SESSION = {
  id: 184,
  mode: "draft_from_template",
  goal: "Answer",
  selectedFactIds: [3],
  selectedTemplateIds: [],
  templateData: {},
  draftPlan: { documents: [{ title: "Answer" }] },
  workflowOptions: {},
};

test("a freshly restored session has nothing unsaved", () => {
  const ws = hydrateSavedSession(SESSION);
  assert.deepEqual(sessionChanges(SESSION, ws), []);
  assert.equal(planChanged(SESSION, ws.draftPlan), false);
});

test("an edited goal or fact selection is unsaved", () => {
  const ws = { ...hydrateSavedSession(SESSION), draftGoal: "Answer and counterclaims", selectedFactIds: [3, 4] };
  assert.deepEqual(sessionChanges(SESSION, ws), ["goal", "selectedFactIds"]);
});

test("an edited plan is unsaved; an empty plan equals no plan", () => {
  assert.equal(planChanged(SESSION, { documents: [{ title: "Motion" }] }), true);
  assert.equal(planChanged({ ...SESSION, draftPlan: {} }, null), false);
});

test("a checkpoint names only the workspace's choices", () => {
  const payload = checkpointFromWorkspace({ ...hydrateSavedSession(SESSION), planningMode: "known", selectedTemplateId: "12" });
  assert.deepEqual(payload.selectedTemplateIds, [12]);
  assert.deepEqual(Object.keys(payload).sort(), [
    "authorProfile", "goal", "instructions", "selectedBlockKeys", "selectedCuratedFacts", "selectedFactIds",
    "selectedSourceResults", "selectedTemplateIds", "templateData", "workflowOptions",
  ]);
});

test("author edits are dirty and survive a checkpoint and reload", () => {
  const authorProfile = { displayName: "Synthetic Reviewer", organization: "Synthetic Office", barNumber: "TEST-ONLY", address: "123 Example Street", email: "reviewer@example.invalid" };
  const ws = { ...hydrateSavedSession(SESSION), authorProfile };
  assert.deepEqual(sessionChanges(SESSION, ws), ["authorProfile"]);
  const payload = checkpointFromWorkspace(ws);
  assert.deepEqual(payload.authorProfile, authorProfile);
  const saved = { ...SESSION, ...payload };
  assert.deepEqual(hydrateSavedSession(saved).authorProfile, authorProfile);
  assert.deepEqual(sessionChanges(saved, hydrateSavedSession(saved)), []);
  assert.deepEqual(sessionChanges(saved, { ...hydrateSavedSession(saved), authorProfile: { ...authorProfile, barNumber: "" } }), ["authorProfile"]);
});

test("blank restored author fields and key order are not edits", () => {
  const saved = { ...SESSION, authorProfile: { displayName: "Reviewer", email: "reviewer@example.invalid" } };
  const ws = { ...hydrateSavedSession(saved), authorProfile: { email: "reviewer@example.invalid", organization: "", preferences: {}, displayName: "Reviewer" } };
  assert.deepEqual(sessionChanges(saved, ws), []);
});

test("saved workflow options come back as they were saved", () => {
  const ws = hydrateSavedSession({ ...SESSION, workflowOptions: { planningMode: "known", clarifyMissingFactsBeforeDraft: false } });
  assert.equal(ws.planningMode, "known");
  assert.equal(ws.clarifyMissingFactsBeforeDraft, false);
});

test("moving within one saved session is not leaving it", () => {
  assert.equal(leavesSavedWork("/drafting/26-0222/sessions/184/plan", "/drafting/26-0222/sessions/184/questions"), false);
  assert.equal(leavesSavedWork("/drafting/26-0222/sessions/184/drafts/1", "/drafting/26-0222/sessions/184/drafts/2"), false);
});

test("another session, case, or task is leaving it", () => {
  assert.equal(leavesSavedWork("/drafting/26-0222/sessions/184/plan", "/drafting/26-0222/sessions/185/plan"), true);
  assert.equal(leavesSavedWork("/drafting/26-0222/sessions/184/plan", "/drafting/26-0222"), true);
  assert.equal(leavesSavedWork("/drafting/26-0222/sessions/184/plan", "/triage/26-0222"), true);
});

test("the save status shows the most pressing state", () => {
  assert.equal(saveStatus({ dirty: true, conflict: true }), "conflict");
  assert.equal(saveStatus({ dirty: true, saving: true }), "saving");
  assert.equal(saveStatus({ dirty: true, failed: true }), "failed");
  assert.equal(saveStatus({ dirty: true }), "dirty");
  assert.equal(saveStatus({}), "saved");
});

test("an advice letter is its own piece of saved work", () => {
  assert.equal(leavesSavedWork("/advice-letters/26-0222/drafts/118", "/advice-letters/26-0222/drafts/118/history"), false);
  assert.equal(leavesSavedWork("/advice-letters/26-0222/drafts/118", "/advice-letters/26-0222/drafts/119"), true);
  assert.equal(leavesSavedWork("/advice-letters/26-0222/drafts/118", "/drafting/26-0222"), true);
});


test("a legacy session inherits signed-in author defaults without false unsaved work", () => {
  const defaults = { displayName: "Synthetic Advocate", signoff: "Respectfully submitted,", barNumber: "TEST-ONLY" };
  const ws = { ...hydrateSavedSession(SESSION), authorProfile: authorProfileForSavedSession(null, defaults) };
  assert.deepEqual(sessionChanges(SESSION, ws, { defaultAuthorProfile: defaults }), []);
  assert.deepEqual(sessionChanges(SESSION, { ...ws, authorProfile: { ...ws.authorProfile, barNumber: "" } }, { defaultAuthorProfile: defaults }), ["authorProfile"]);
});

test("a partial saved profile inherits defaults, but explicit blank fields stay blank", () => {
  const defaults = { displayName: "Current Advocate", signoff: "Respectfully submitted,", barNumber: "TEST-ONLY" };
  const saved = { ...SESSION, authorProfile: { displayName: "Saved Advocate", barNumber: "" } };
  const authorProfile = authorProfileForSavedSession(saved.authorProfile, defaults);
  assert.deepEqual(authorProfile, { displayName: "Saved Advocate", signoff: "Respectfully submitted,", barNumber: "" });
  const ws = { ...hydrateSavedSession(saved), authorProfile };
  assert.deepEqual(sessionChanges(saved, ws, { defaultAuthorProfile: defaults }), []);
  assert.deepEqual(sessionChanges(saved, { ...ws, authorProfile: { ...authorProfile, barNumber: "NEW-TEST" } }, { defaultAuthorProfile: defaults }), ["authorProfile"]);
});

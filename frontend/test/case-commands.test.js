import test from "node:test";
import assert from "node:assert/strict";
import { caseCommandHref, isCaseCommand } from "../src/state/caseCommands.js";

test("the composer recognizes commands while leaving signatures, paths and prose alone", () => {
  for (const command of ["/drafts", " /reviews ", "/UNKNOWN", "/drafts extra"]) assert.ok(isCaseCommand(command));
  for (const text of ["/s/ Attorney", "/court/path", "Please /drafts", ""]) assert.equal(isCaseCommand(text), false);
});

test("command snapshots link only to typed draft and review targets", () => {
  assert.equal(caseCommandHref("MAT", {kind: "draft", sessionId: 2, draftId: 3}), "/drafting/MAT/sessions/2/drafts/3");
  const id = "843ca0fc-e02f-490d-a7a8-07e3698d6677";
  assert.ok(caseCommandHref("MAT", {kind: "review", threadId: 7, reviewId: id}).endsWith("/7#review-" + id));
  assert.equal(caseCommandHref("MAT", {kind: "draft", sessionId: 1, draftId: "-1"}), null);
  assert.equal(caseCommandHref("MAT", {kind: "review", threadId: 1, reviewId: "invalid"}), null);
  assert.equal(caseCommandHref("MAT", {kind: "link", href: "/foreign"}), null);
});

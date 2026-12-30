import assert from "node:assert/strict";
import test from "node:test";
import { paragraphChoices, selectionSearch, selectionFromSearch, isCurrentReview, activeReview } from "../src/state/paragraphReview.js";

test("the selected saved paragraph survives reload, including section keys with URL punctuation", () => {
  const target = { draftId: 7, revision: 0, index: 1, key: "facts & events" };
  assert.deepEqual(selectionFromSearch(selectionSearch(target)), target);
  assert.deepEqual(paragraphChoices("First\r\n \nSecond<br />Third"), ["First", "Second", "Third"]);
  assert.equal(selectionFromSearch("?draft=7&section=facts&revision=0"), null);
  assert.equal(selectionFromSearch("?draft=7&section=facts&revision=0&paragraph=-1"), null);
});

test("changes to either the draft or its selected material require a fresh review", () => {
  const review = { target: { revision: 1, sessionRevision: 3 }, currentRevision: 1, currentSessionRevision: 3 };
  assert.equal(isCurrentReview(review), true);
  assert.equal(isCurrentReview({ ...review, currentSessionRevision: 4 }), false);
  assert.equal(isCurrentReview({ ...review, currentRevision: 2 }), false);
  assert.equal(activeReview([{ review: { status: "running" } }]).status, "running");
  assert.equal(activeReview([{}, { review: { status: "failed" } }]), undefined);
});

test("the chat picker addresses the same saved paragraph as the editor", async () => {
  const { draftParagraphs } = await import("../src/state/paragraphReview.js");
  const paragraphs = draftParagraphs([{ id: 8, revision: 3, title: "Test draft", sections: [
    { key: "facts", label: "Facts", body: "\nFirst.\n\nSecond." },
    { key: "relief", label: "Relief", body: "Third." },
  ] }]);
  assert.equal(paragraphs.length, 3);
  assert.deepEqual(paragraphs[1].target, { draftId: 8, revision: 3, key: "facts", index: 1 });
  assert.equal(paragraphs[2].target.index, 0);
});

test("late progress cannot revive a stopped run", async () => {
  const { updateReviewStage, lookupOutcome } = await import("../src/state/paragraphReview.js");
  const stopped = [{ review: { id: "a", status: "cancelled" } }];
  assert.deepEqual(updateReviewStage(stopped, "a", "Reading a passage"), stopped);
  const updated = updateReviewStage([{ review: { id: "b", status: "running" } }], "b", "Opening");
  assert.equal(updated[0].review.progress, "Opening");
  assert.equal(lookupOutcome({result: {error: "Outside scope"}}), "Outside scope");
  assert.equal(lookupOutcome({result: []}), "No matches");
});

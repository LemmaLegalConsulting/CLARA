import test from "node:test";
import assert from "node:assert/strict";
import { casePageMeta, mergeCasePages } from "../src/components/casePages.js";

test("continuations retain prior rows, update duplicates, and sort loaded rows", () => {
  const rows = mergeCasePages([{ id: "manual", title: "Local" }, { id: "a", title: "old" }], [{ id: "b", openedAt: "2026-02-01" }, { id: "a", title: "Updated", openedAt: "2026-03-01" }], "opened");
  assert.deepEqual(rows.map(r => r.id), ["a", "b", "manual"]);
  assert.equal(rows[0].title, "Updated");
});
test("empty authorized batches preserve a continuation and accumulated facets", () => {
  const meta = casePageMeta({ problemCodes: ["Housing"] }, { cases: [], sourceCursor: "next", sourceComplete: false, hasMore: true, problemCodes: ["Benefits"] }, true);
  assert.equal(meta.sourceCursor, "next");
  assert.equal(meta.sourceComplete, false);
  assert.equal(meta.hasMore, true);
  assert.deepEqual(meta.problemCodes, ["Benefits", "Housing"]);
});
test("a new search clears previous cursor and facets", () => {
  assert.deepEqual(casePageMeta({ sourceCursor: "old", problemCodes: ["Old"] }, { cases: [], sourceComplete: true }), { total: 0, hasMore: false, sourceCursor: "", sourceComplete: true, problemCodes: [] });
});

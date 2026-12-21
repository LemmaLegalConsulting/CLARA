import test from "node:test";
import assert from "node:assert/strict";
import { researchChatView } from "../src/state/researchChat.js";

test("an older history read cannot overwrite a turn that completed during the read", () => {
  const turn = { threadId: 11, revision: 2, messages: ["Local answer"] };
  const history = { routeId: null, loaded: true, revision: 1, messages: ["Saved history"] };
  const view = (overrides) => researchChatView({ routeId: null, currentId: 11, history, turn, ...overrides });
  assert.deepEqual(view({}).messages, turn.messages);
  assert.deepEqual(view({ history: { ...history, revision: 2 } }).messages, history.messages);
  assert.deepEqual(view({ currentId: 22 }).messages, history.messages);
  assert.deepEqual(view({ routeId: 33 }).messages, []);
  assert.equal(view({ routeId: 33, history: { ...history, routeId: 33 } }).visibleTurn, null);
});

test("a first pending question belongs to the current chat before it has a server ID", () => {
  const history = { routeId: null, loaded: true, revision: 0, messages: [] };
  const turn = { threadId: null, pending: true, messages: ["First question"] };
  const current = researchChatView({ routeId: null, currentId: null, history, turn });
  assert.deepEqual(current.messages, turn.messages);
  const archive = researchChatView({ routeId: 12, currentId: null, history: { ...history, routeId: 12 }, turn });
  assert.equal(archive.visibleTurn, null);
});

test("an error rolls back optimism but retains history refreshed during the send", () => {
  const history = { routeId: null, loaded: true, revision: 0, messages: ["A"] };
  const turn = { threadId: 11, revision: 2, error: "failed", baseHistory: history, messages: ["A", "B"] };
  const view = (read) => researchChatView({ routeId: null, history: read, turn, currentId: 11 });
  assert.deepEqual(view(history).messages, ["A", "B"]);
  assert.deepEqual(view({ ...history, messages: ["A", "B", "C"] }).messages, ["A", "B", "C"]);
});

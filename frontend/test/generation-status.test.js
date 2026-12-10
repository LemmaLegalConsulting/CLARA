import assert from "node:assert/strict";
import test from "node:test";
import { sectionGenerationStatus } from "../src/editor/generationStatus.js";

test("permission to generate is not evidence of AI authorship", () => {
  for (const config of [{ aiLatitude: "generate" }, { aiFillMode: "constrained_generation" }]) {
    assert.equal(sectionGenerationStatus({ ...config, origin: "template" }), null);
    assert.equal(sectionGenerationStatus({ ...config, origin: "human" }), null);
    assert.equal(sectionGenerationStatus(config).label, "AI use unverified");
  }
});

test("AI-generated requires both AI origin and a recorded successful call", () => {
  assert.deepEqual(sectionGenerationStatus({ origin: "ai", aiGeneration: { status: "succeeded" } }), { label: "AI", title: "AI-generated" });
  assert.equal(sectionGenerationStatus({ origin: "ai" }).label, "AI use unverified");
  assert.equal(sectionGenerationStatus({ origin: "ai", aiGeneration: { status: "failed" } }).label, "AI use unverified");
});

test("disabled AI is reported without claiming that a model wrote the text", () => {
  const status = sectionGenerationStatus({ origin: "template", aiGeneration: { status: "disabled" } });
  assert.equal(status.label, "AI off");
  assert.match(status.title, /No model generated/);
  assert.equal(sectionGenerationStatus({ origin: "template" }), null);
});

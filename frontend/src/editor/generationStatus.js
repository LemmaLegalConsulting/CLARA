// Configuration describes what a model may do; origin records what wrote the text.
export function sectionGenerationStatus(block) {
  if (block.origin === "ai" && block.aiGeneration?.status === "succeeded") {
    return { label: "AI", title: "AI-generated" };
  }
  if (block.aiGeneration?.status === "disabled") {
    return { label: "AI off", title: "AI drafting was turned off. No model generated this section." };
  }
  if (block.origin === "ai" || (!block.origin && (block.aiLatitude === "generate" || block.aiFillMode === "constrained_generation"))) {
    return { label: "AI use unverified", title: "This older section does not record a successful model call." };
  }
  return null;
}

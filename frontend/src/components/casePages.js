/** Merge explicit LegalServer batches without duplicates or lost local cases. */
export function mergeCasePages(current, incoming, sort = "activity") {
  const byId = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) byId.set(item.id, item);
  const date = sort === "opened" ? "openedAt" : "lastActivityAt";
  return [...byId.values()].sort((a, b) => (
    String(b[date] || "").localeCompare(String(a[date] || ""))
    || String(a.title || a.client || "").localeCompare(String(b.title || b.client || ""))
  ));
}

export function casePageMeta(previous, response, append = false) {
  return {
    total: response.total ?? (response.cases || []).length,
    hasMore: Boolean(response.hasMore),
    sourceCursor: response.sourceCursor || "",
    sourceComplete: response.sourceComplete !== false,
    problemCodes: [...new Set([...(append ? previous.problemCodes || [] : []), ...(response.problemCodes || [])])].sort(),
  };
}

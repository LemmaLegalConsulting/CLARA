import { expect, test } from "@playwright/test";

// Acceptance journeys for readable, reload-safe routes (issue #73), against a
// stubbed API that can change its answers mid-test: who is signed in, and
// whether the server has woken up yet. Like screens-render.spec.js it needs no
// Django, no database, and no LegalServer.

const CASE_A = {
  id: "MID-1", routeCaseKey: "26-0001", caseNumber: "26-0001", client: "Sample Client",
  matter: "Summary process", posture: "Answer due", sourceSystem: "Sample", facts: [], documents: [], notes: [],
};
const SESSION = {
  id: 184, mode: "draft_from_template", status: "draft_review", matter: CASE_A, template: null,
  selectedFactIds: [], selectedCuratedFacts: [], selectedSourceResults: [], selectedBlockKeys: [],
  authorProfile: {}, templateData: {}, goal: "Answer the complaint", instructions: "Answer the complaint",
  draftPlan: { documents: [{ title: "Answer to complaint" }] }, missingInformation: [], selectedTemplateIds: [],
  workflowOptions: {}, revision: 2, updatedAt: "2026-09-25T12:00:00Z",
};

function user(username) {
  return { isAuthenticated: true, name: username, username, profile: {} };
}

// server.signedIn: null or a username; server.canOpen(username) -> bool;
// server.wakeFailures: 500s left before case lookups answer.
async function stubServer(page, server) {
  const writes = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    if (request.method() !== "GET") writes.push(`${request.method()} ${path}`);
    const json = (body, status = 200) => route.fulfill({ status, json: body });

    if (path === "/auth/me/") return json({ user: server.signedIn ? user(server.signedIn) : { isAuthenticated: false } });
    if (path === "/auth/login/") {
      server.signedIn = request.postDataJSON().username;
      return json({ user: user(server.signedIn) });
    }
    if (path === "/auth/logout/") {
      server.signedIn = null;
      return json({ ok: true });
    }
    if (!server.signedIn) return json({ error: "Authentication required" }, 401);
    if (path === "/cases/by-route-key/") {
      if (server.wakeFailures > 0) {
        server.wakeFailures -= 1;
        return route.fulfill({ status: 500, contentType: "text/html", body: "<h1>Server Error</h1>" });
      }
      const key = url.searchParams.get("key");
      if ((key === "26-0001" || key === "MID-1") && server.canOpen(server.signedIn)) return json({ case: CASE_A });
      return json({ error: "Case not found or not available to this user" }, 404);
    }
    if (path === "/cases/") return json({ cases: server.canOpen(server.signedIn) ? [CASE_A] : [], legalserver: null, total: 1 });
    if (path === "/drafting-sessions/184/") return json({ session: SESSION, resume: { recommendedView: "plan", draftIds: [], lastDraftId: null } });
    if (path === "/drafting-sessions/184/drafts/") return json({ drafts: [] });
    if (path === "/bootstrap/") return json({ sources: [], legalserverSave: {}, modes: [] });
    if (path === "/templates/") return json({ templates: [] });
    if (path === "/triage/rubrics/") return json({ rubrics: [] });
    return json({});
  });
  return writes;
}

async function signIn(page, username) {
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Secret").fill("not-a-real-secret");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("password sign-in waits for the initial session and CSRF handshake", async ({ page }) => {
  const writes = await stubServer(page, { signedIn: null, canOpen: () => true, wakeFailures: 0 });
  let releaseHandshake;
  const handshake = new Promise((resolve) => { releaseHandshake = resolve; });
  await page.route("**/api/auth/me/", async (route) => {
    await handshake;
    await route.fulfill({ json: { user: { isAuthenticated: false } } });
  });
  await page.goto("/");
  await page.getByLabel("Username").fill("ada");
  await page.getByLabel("Secret").fill("not-a-real-secret");
  const submit = page.getByRole("button", { name: "Sign in", exact: true });
  try {
    await expect(submit).toBeDisabled();
    await page.getByLabel("Secret").press("Enter");
    expect(writes).not.toContain("POST /auth/login/");
  } finally {
    releaseHandshake();
  }
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect(page.getByRole("heading", { name: "Cases" })).toBeVisible();
});

test("a deep link survives signing in with a password", async ({ page }) => {
  await stubServer(page, { signedIn: null, canOpen: () => true, wakeFailures: 0 });
  await page.goto("/drafting/26-0001/sessions/184/plan");
  await signIn(page, "ada");
  await expect(page).toHaveURL(/\/drafting\/26-0001\/sessions\/184\/plan$/);
  await expect(page.locator(".topbar-case")).toContainText(CASE_A.client);
  await expect(page.locator(".stepper")).toBeVisible();
});

test("another account signing in on the same tab never sees the last account's case", async ({ page }) => {
  await stubServer(page, { signedIn: "ada", canOpen: (name) => name === "ada", wakeFailures: 0 });
  await page.goto("/cases/26-0001");
  await expect(page.locator(".topbar-case")).toContainText(CASE_A.client);

  await page.getByRole("button", { name: "ada" }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await signIn(page, "bob");
  await expect(page.getByRole("heading", { name: "Case 26-0001 is not available" })).toBeVisible();
  await expect(page.getByText(CASE_A.client)).toHaveCount(0);
});

test("a link opened while the server is waking up opens once it answers", async ({ page }) => {
  await stubServer(page, { signedIn: "ada", canOpen: () => true, wakeFailures: 2 });
  await page.goto("/triage/26-0001");
  await expect(page.locator(".topbar-case")).toContainText(CASE_A.client, { timeout: 20_000 });
  await expect(page.getByText("is not available")).toHaveCount(0);
});

test("Back and Forward through saved work never send anything", async ({ page }) => {
  const writes = await stubServer(page, { signedIn: "ada", canOpen: () => true, wakeFailures: 0 });
  await page.goto("/cases/26-0001");
  await expect(page.locator(".topbar-case")).toContainText(CASE_A.client);
  await page.goto("/drafting/26-0001");
  await page.goto("/drafting/26-0001/sessions/184");
  await expect(page).toHaveURL(/\/sessions\/184\/plan$/);
  await page.goto("/triage/26-0001");
  for (let pass = 0; pass < 2; pass += 1) {
    await page.goBack();
    await page.goBack();
    await page.goForward();
    await page.goForward();
  }
  await expect(page).toHaveURL(/\/triage\/26-0001$/);
  expect(writes).toEqual([]);
});

test("New chat clears the last AI status and preserves the archived answer", async ({ page }, testInfo) => {
  await stubServer(page, { signedIn: "Demo", canOpen: () => false });
  const question = "Find the synthetic library entry.";
  const answer = "The synthetic entry is on shelf A.";
  const thread = { id: 17, preview: question, active: false };
  const messages = [];
  let rejectArchive = true;
  let finishArchive;
  const archiveGate = new Promise((resolve) => { finishArchive = resolve; });
  let archived = false;
  await page.route("**/api/research/**", async (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      const viewingArchive = new URL(request.url()).searchParams.get("threadId") === String(thread.id);
      return route.fulfill({ json: {
        messages: !archived || viewingArchive ? messages : [],
        threads: archived ? [thread] : [],
        currentThreadId: messages.length && !archived ? thread.id : null,
      } });
    }
    const payload = request.postDataJSON();
    if (payload.action === "new_thread") {
      if (rejectArchive) return route.fulfill({ status: 503, json: { error: "Synthetic archive unavailable" } });
      await archiveGate;
      archived = true;
      return route.fulfill({ json: { threads: [thread] } });
    }
    expect(payload).toMatchObject({ query: question, useAi: true });
    messages.push({ role: "user", content: question }, { role: "assistant", content: answer, usedAi: true });
    return route.fulfill({ json: { threadId: thread.id, results: [], answer, usedAi: true } });
  });

  await page.goto("/research/chats");
  await page.getByLabel("Research question").fill(question);
  await page.getByRole("button", { name: "Ask sources with AI" }).click();
  const status = page.getByRole("status").filter({ hasText: /AI wrote the answer|Searched without AI/ });
  await expect(status).toContainText("AI wrote the answer");
  await expect(status).toContainText(question);
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(page.getByText("Synthetic archive unavailable")).toBeVisible();
  await expect(status).toContainText(question);
  await expect(page.getByText(answer, { exact: true })).toBeVisible();
  rejectArchive = false;
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(page.getByLabel("Research question")).not.toBeEditable();
  finishArchive();
  await expect(page.getByLabel("Research question")).toBeEditable();
  await expect(page.getByRole("option", { name: question })).toHaveCount(1);
  await expect(status).toHaveCount(0);
  await expect(page.getByText(answer, { exact: true })).toHaveCount(0);
  await testInfo.attach("new-chat", { body: await page.screenshot(), contentType: "image/png" });
  await page.getByLabel("Research chat threads").selectOption(String(thread.id));
  const transcript = page.getByLabel("Research conversation");
  await expect(transcript).toContainText(answer);
  await expect(transcript.getByText("AI answer", { exact: true })).toBeVisible();
  await expect(status).toHaveCount(0);
});

for (const outcome of ["answer", "failure", "conflict", "return before answer", "first answer before archive history"]) {
  test(`switching Research threads during a pending ${outcome} keeps the archive isolated`, async ({ page }, testInfo) => {
    await stubServer(page, { signedIn: "Demo", canOpen: () => false });
    const active = { id: 11, active: true, preview: "Current synthetic thread" };
    const archive = { id: 12, active: false, preview: "Archived synthetic thread" };
    const currentHistory = [{ role: "assistant", content: "Current shelf record.", usedAi: false }];
    const archiveHistory = [{ role: "assistant", content: "Archived shelf record.", usedAi: true }];
    const question = "Find the second synthetic shelf.";
    const answer = "It is on the second shelf.";
    const failure = "Synthetic search unavailable";
    const releaseSearch = Promise.withResolvers();
    const receivedSearch = Promise.withResolvers();
    const releaseArchive = Promise.withResolvers();
    const posts = [];
    const firstSend = outcome === "first answer before archive history";
    let currentId = firstSend ? null : active.id;
    if (firstSend) currentHistory.length = 0;
    await page.route("**/api/research/**", async (route) => {
      const request = route.request();
      if (request.method() === "GET") {
        const viewingArchive = new URL(request.url()).searchParams.get("threadId") === String(archive.id);
        const viewingOrigin = new URL(request.url()).searchParams.get("threadId") === String(active.id);
        const currentAtRead = currentId;
        if (viewingArchive) await releaseArchive.promise;
        return route.fulfill({ json: {
          threadId: viewingArchive ? archive.id : viewingOrigin ? active.id : currentId, currentThreadId: currentAtRead,
          threads: currentAtRead == null ? [archive] : [{ ...active, active: currentAtRead === active.id }, archive],
          messages: viewingArchive ? archiveHistory : currentId === active.id || viewingOrigin ? currentHistory : [],
        } });
      }
      const payload = request.postDataJSON();
      posts.push({ query: payload.query, threadId: payload.threadId });
      if (posts.length === 1) {
        receivedSearch.resolve();
        await releaseSearch.promise;
        if (outcome === "failure" || outcome === "conflict") {
          if (outcome === "conflict") {
            currentId = 21;
            return route.fulfill({ status: 409, json: { error: "Synthetic stale chat", conflict: "thread" } });
          }
          return route.fulfill({ status: 503, json: { error: failure } });
        }
      }
      if (firstSend) currentId = active.id;
      currentHistory.push({ role: "user", content: question }, { role: "assistant", content: answer, usedAi: true });
      return route.fulfill({ json: { threadId: active.id, results: [], answer, usedAi: true } });
    });

    const picker = page.getByRole("combobox", { name: "Research chat threads" });
    const transcript = page.getByLabel("Research conversation");
    const submit = page.getByRole("button", { name: "Ask sources with AI" });
    const input = page.getByRole("textbox", { name: "Research question" });
    const operation = page.getByRole("status").filter({ hasText: /AI wrote the answer|Searched without AI/ });
    if (outcome === "failure") await page.setViewportSize({ width: 320, height: 800 });
    await page.goto("/research/chats");
    await expect(picker.getByRole("option", { name: archive.preview })).toHaveCount(1);
    if (!firstSend) await expect(transcript).toContainText("Current shelf record.");
    await input.fill(question);
    await submit.click();
    await receivedSearch.promise;
    await picker.focus();
    await picker.press("ArrowDown");
    await expect(page).toHaveURL(/\/research\/chats\/12$/);
    const response = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/research/"));
    try {
      await expect(page.getByText(question, { exact: true })).toHaveCount(0);
      await expect(submit).toBeDisabled();
      if (firstSend) {
        releaseSearch.resolve();
        await (await response).finished();
      }
      releaseArchive.resolve();
      await expect(transcript).toContainText("Archived shelf record.");
      await expect(submit.locator(".spin")).toHaveCount(0);
      await expect(page.getByRole("status").filter({ hasText: /Searching sources…/ })).toHaveCount(0);
      if (outcome === "return before answer") {
        await picker.press("ArrowUp");
        // The history loader and search each keep a persistent live region.
        const searching = page.getByRole("status").filter({ hasText: /^Searching sources…$/ });
        await expect(searching).toHaveCount(1);
        await expect(searching).toBeVisible();
        await expect(transcript).toContainText(question);
        await expect(submit).toBeDisabled();
        releaseSearch.resolve();
        await (await response).finished();
        await expect(transcript.getByText(answer, { exact: true })).toHaveCount(1);
        await expect(operation).toContainText(question);
        expect(posts).toEqual([{ query: question, threadId: active.id }]);
        return;
      }
      releaseSearch.resolve();
      await (await response).finished();
      await expect(page.getByRole("button", { name: "New chat" })).toBeEnabled();
      const screenshot = testInfo.outputPath(`archive-after-${outcome}.png`);
      await page.screenshot({ path: screenshot });
      await testInfo.attach("selected archive", { path: screenshot, contentType: "image/png" });
      await expect(transcript).toContainText("Archived shelf record.");
      await expect(transcript).not.toContainText("Current shelf record.");
      await expect(operation).toHaveCount(0);
      await expect(page.getByText(failure)).toHaveCount(0);
      await expect(page.getByText(/A new chat was started in another window/)).toHaveCount(0);
      await expect(transcript.getByText("AI answer", { exact: true })).toBeVisible();
      await expect(input).toHaveValue("");
      await expect(picker).toBeFocused();
      await expect(submit).toBeDisabled();
    } finally {
      releaseArchive.resolve();
      releaseSearch.resolve();
    }
    await picker.press("ArrowUp");
    if (outcome === "conflict") {
      await expect(picker.getByRole("option", { name: active.preview })).toHaveCount(1);
      await expect(input).toHaveValue("");
      await picker.selectOption(String(active.id));
    }
    if (!firstSend) await expect(transcript).toContainText("Current shelf record.");
    if (outcome === "failure") {
      await expect(page.getByRole("alert")).toContainText(failure);
      await expect(input).toHaveValue(question);
      await submit.click();
    }
    if (outcome === "conflict") {
      await expect(page.getByRole("alert")).toContainText("A new chat was started in another window");
      await expect(input).toHaveValue(question);
      await expect(submit).toBeDisabled();
      await page.getByRole("button", { name: "Move unsent question to current chat" }).click();
      await expect(input).toHaveValue(question);
      await expect(submit).toBeEnabled();
    } else {
      await expect(transcript.getByText(answer, { exact: true })).toHaveCount(1);
      await expect(operation).toContainText(question);
    }
    const expectedPost = { query: question, threadId: firstSend ? undefined : active.id };
    expect(posts).toEqual(outcome === "failure" ? [expectedPost, expectedPost] : [expectedPost]);
  });
}

test("archive history can be retried and a superseded read cannot replace it", async ({ page }) => {
  await stubServer(page, { signedIn: "Demo", canOpen: () => false });
  const threads = [
    { id: 12, preview: "First archive", active: false },
    { id: 13, preview: "Second archive", active: false },
  ];
  const firstRead = Promise.withResolvers();
  const releaseFirst = Promise.withResolvers();
  const firstSettled = Promise.withResolvers();
  let secondReads = 0;
  await page.route("**/api/research/**", async (route) => {
    expect(route.request().method()).toBe("GET");
    const id = Number(new URL(route.request().url()).searchParams.get("threadId"));
    if (id === 12) {
      firstRead.resolve();
      await releaseFirst.promise;
    } else if (id === 13 && ++secondReads === 1) {
      return route.fulfill({ status: 503, json: { error: "Synthetic history unavailable" } });
    }
    try {
      await route.fulfill({ json: { threads, currentThreadId: 11, messages: [
        { role: "assistant", content: `History for shelf ${id || 11}.`, usedAi: false },
      ] } });
    } finally {
      if (id === 12) firstSettled.resolve();
    }
  });
  const picker = page.getByRole("combobox", { name: "Research chat threads" });
  const transcript = page.getByLabel("Research conversation");
  await page.goto("/research/chats");
  await expect(transcript).toContainText("History for shelf 11.");
  await picker.selectOption("12");
  await firstRead.promise;
  try {
    await picker.press("ArrowDown");
    await expect(page.getByRole("alert")).toContainText("Synthetic history unavailable");
    // A stable aria-controls target may stay mounted, but must be empty and hidden.
    await expect(transcript).toBeEmpty();
    await expect(transcript).toHaveCSS("display", "none");
    await expect(transcript).toBeHidden();
    await expect(page.getByRole("region", { name: "Research conversation" })).toHaveCount(0);
    await page.getByRole("button", { name: "Retry loading conversation" }).click();
    await expect(transcript).toContainText("History for shelf 13.");
  } finally {
    releaseFirst.resolve();
  }
  await firstSettled.promise;
  await expect(picker).toBeFocused();
  await expect(picker).toHaveValue("13");
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(transcript).toHaveText(/History for shelf 13\./);
  await expect(transcript).toBeVisible();
  await expect(transcript.locator(".research-message")).toHaveCount(1);
  await expect(page.getByText(/History for shelf (11|12)\./)).toHaveCount(0);
  expect(secondReads).toBe(2);
});

test("case command results reopen a resolved review without reloading the workspace", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const reviewId = "9c9830c4-b96c-4c06-b2dc-7a8a97fb94fe";
  const target = { draftId: 7, sessionId: 184, key: "facts", index: 0, revision: 1, sessionRevision: 2,
    title: "Sample answer", label: "Facts", paragraph: "Sample saved paragraph." };
  const entry = { id: 2, role: "assistant", content: "Review complete.", review: {
    id: reviewId, target, status: "complete", scope: "selected", currentRevision: 2, currentSessionRevision: 2,
    proposal: { id: 12, status: "rejected" }, result: { passages: [], gaps: [], citations: [], trace: [], inventoryCount: 0 },
  } };
  const messages = [];
  const commands = { "/reviews": "My pending paragraph decisions" };
  await page.route("**/api/cases/MID-1/chat/**", async route => {
    const req = route.request();
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      expect(body.content).toBe("/reviews");
      expect(body.requestId).toBeTruthy();
      const inventory = { total: 1, items: [{ kind: "review", threadId: 8, reviewId, label: "Sample answer · paragraph 1" }] };
      messages.push({ role: "assistant", content: "Found a pending decision.", inventory });
      return route.fulfill({ json: { threadId: 8, message: "Found a pending decision.", inventory } });
    }
    return route.fulfill({ json: { commands, currentThreadId: 8, threadId: 8, threads: [],
      messages: new URL(req.url()).searchParams.has("threadId") ? [entry, ...messages] : messages } });
  });
  await page.goto("/chat/26-0001");
  await page.evaluate(() => { window.workspaceNavigationMarker = "same document"; });
  await page.getByText("Case chat commands", { exact: true }).click();
  await page.getByRole("button", { name: "/reviews · My pending paragraph decisions" }).click();
  await page.getByRole("link", { name: "Sample answer · paragraph 1" }).click();
  await expect(page).toHaveURL(new RegExp("/threads/8#review-" + reviewId + "$"));
  const card = page.getByRole("region", { name: "Paragraph review" });
  await expect(card).toContainText("Sample saved paragraph.");
  await expect(card.getByRole("button", { name: "Apply edit" })).toHaveCount(0);
  expect(await page.evaluate(() => window.workspaceNavigationMarker)).toBe("same document");
});

test("a running paragraph check polls its stage and can be stopped after reopening the thread", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const reviewId = "fdf029bb-59b0-48b3-9cce-388750fe1c01";
  let stopped = false;
  let threadReads = 0;
  let progressReads = 0;
  await page.route("**/api/cases/MID-1/chat/**", async route => {
    const req = route.request();
    const params = new URL(req.url()).searchParams;
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      expect(body.action).toBe("stop_review");
      expect(body.reviewId).toBe(reviewId);
      expect(String(body.threadId)).toBe("8");
      stopped = true;
      return route.fulfill({ json: { status: "cancelled" } });
    }
    if (params.has("reviewProgress")) {
      expect(params.get("reviewProgress")).toBe(reviewId);
      expect(params.get("threadId")).toBe("8");
      progressReads++;
      return route.fulfill({ json: { id: reviewId, status: "running", stage: "Reading a source passage", refreshThread: false } });
    }
    threadReads++;
    const review = { id: reviewId, scope: "selected", status: stopped ? "cancelled" : "running",
      target: { draftId: 7, sessionId: 184, key: "facts", index: 0, revision: 1, sessionRevision: 2,
        label: "Facts", title: "Test draft", paragraph: "Sample saved paragraph." },
      currentRevision: 1, currentSessionRevision: 2, progress: "Reading the saved paragraph", result: {} };
    return route.fulfill({ json: { messages: [{ role: "assistant", content: stopped ? "This paragraph review was stopped." : "Reviewing.", review }],
      currentThreadId: 8, threadId: 8, threads: [] } });
  });
  await page.goto("/chat/26-0001/threads/8");
  await expect(page.getByRole("region", { name: "Paragraph review" })).toContainText("Reading a source passage");
  expect(progressReads).toBeGreaterThan(0);
  const readsBeforeStop = threadReads;
  await page.getByRole("button", { name: "Stop review" }).click();
  await expect(page.getByText("This paragraph review was stopped.", { exact: true })).toBeVisible();
  expect(threadReads).toBe(readsBeforeStop + 1);
  await page.reload();
  await expect(page.getByText("This paragraph review was stopped.", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop review" })).toHaveCount(0);
});

test("an implicit current chat stays bound to its displayed thread when another window archives it", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const reviewId = "88c79931-db6e-43c5-a3dc-06c5866590f8";
  let archived = false;
  const posts = [];
  await page.route("**/api/cases/MID-1/chat/**", async route => {
    const req = route.request();
    const params = new URL(req.url()).searchParams;
    if (req.method() === "POST") { posts.push(req.postDataJSON()); return route.fulfill({ json: {} }); }
    if (params.get("reviewProgress")) {
      archived = true;
      return route.fulfill({ json: { id: reviewId, status: "cancelled", refreshThread: true } });
    }
    const currentThreadId = archived ? 9 : 8;
    const threadId = Number(params.get("threadId")) || currentThreadId;
    const review = { id: reviewId, scope: "selected", status: archived ? "cancelled" : "running", result: {},
      target: { draftId: 7, sessionId: 184, key:"facts", index:0, revision:1, title:"Sample", label:"Facts", paragraph:"Old paragraph." } };
    return route.fulfill({ json: { threads: [], threadId, currentThreadId,
      messages: threadId === 8 ? [{ role:"assistant", content:"First thread", review }] : [{ role:"assistant", content:"Second thread" }] } });
  });
  await page.goto("/chat/26-0001");
  await expect(page.getByRole("alert")).toContainText("conversation changed in another window");
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "New chat", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Clear", exact: true })).toBeDisabled();
  await expect(page.getByText("First thread", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Open the current chat", exact: true }).click();
  await expect(page.getByText("Second thread", { exact: true })).toBeVisible();
  await expect(page.getByText("First thread", { exact: true })).toHaveCount(0);
  expect(posts).toEqual([]);
});

test("find prepares the composer and displays a saved literal excerpt before any draft exists", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const commands = { "/find": "Find a phrase in local case evidence" };
  const evidenceSearch = { hits: [{ documentId: "note1", kind: "case_note", title: "Synthetic receipt",
    dateLabel: "Posted: 2024-03-01", startCharacter: 12, endCharacter: 16,
    before: "<i>Tenant: ", match: "March", after: "</i>"}] };
  const messages = [];
  await page.route("**/api/cases/MID-1/chat/**", async route => {
    const req = route.request();
    if (req.method() === "POST") {
      expect(req.postDataJSON().content).toBe("/find March");
      messages.push({ role: "assistant", content: "Found a match.", evidenceSearch });
      return route.fulfill({ json: { threadId: 6, message: "Found a match.", evidenceSearch } });
    }
    return route.fulfill({ json: { commands, currentThreadId: 6, threadId: 6, threads: [], messages } });
  });
  await page.goto("/chat/26-0001");
  const input = page.getByRole("textbox", { name: "Message", exact: true });
  await input.fill("March");
  await page.getByText("Case chat commands", { exact: true }).click();
  await page.getByRole("button", { name: /^\/find ·/ }).click();
  await expect(input).toBeFocused();
  await expect(input).toHaveValue("/find March");
  expect(messages).toEqual([]);
  await input.press("Enter");
  await expect(page.locator("blockquote mark")).toHaveText("March");
  await page.reload();
  await expect(page.locator("blockquote")).toHaveText("<i>Tenant: March</i>");
  await expect(page.locator("blockquote i")).toHaveCount(0);
  await expect(page.getByText(/Characters 12–16/)).toBeVisible();
});

test("a command retried after New chat gets a new request ID", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const commands = { "/drafts": "Find saved drafts" };
  const ids = [];
  await page.route("**/api/cases/MID-1/chat/**", async route => {
    const req = route.request();
    if (req.method() === "GET") return route.fulfill({ json: { messages: [], commands, threadId: 7, currentThreadId: 7 } });
    const body = req.postDataJSON();
    if (body.action === "new_thread") return route.fulfill({ json: { threads: [] } });
    ids.push(body.requestId);
    if (ids.length === 1) return route.abort("connectionreset");
    return route.fulfill({ json: { threadId: 8, message: "Current draft list." } });
  });
  await page.goto("/chat/26-0001");
  const input = page.getByLabel("Message", { exact: true });
  await input.fill("/drafts");
  await input.press("Enter");
  await expect(page.getByRole("button", { name: "New chat", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await input.fill("/drafts");
  await input.press("Enter");
  await expect(page.getByText("Current draft list.", { exact: true })).toBeVisible();
  expect(ids).toHaveLength(2);
  expect(ids[0]).not.toBe(ids[1]);
});

test("a late evidence result cannot enter another matter's transcript", async ({ page }) => {
  await stubServer(page, { signedIn: "advocate", canOpen: () => true });
  const other = { ...CASE_A, id: "MID-2", routeCaseKey: "26-0002", caseNumber: "26-0002", client: "Second Client" };
  await page.route("**/api/cases/by-route-key/**", route => {
    const key = new URL(route.request().url()).searchParams.get("key");
    return route.fulfill({ json: { case: key === other.routeCaseKey ? other : CASE_A } });
  });
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route("**/api/cases/*/chat/**", async route => {
    if (route.request().method() === "POST") {
      await gate;
      return route.fulfill({ json: { threadId: 9, message: "First matter private excerpt." } });
    }
    const second = route.request().url().includes("MID-2");
    return route.fulfill({ json: { threadId: second ? 10 : 9, currentThreadId: second ? 10 : 9,
      messages: [{ role: "assistant", content: second ? "Second matter transcript." : "First matter transcript." }] } });
  });
  await page.goto("/chat/26-0001");
  await expect(page.getByText("First matter transcript.", { exact: true })).toBeVisible();
  const posted = page.waitForRequest(req => req.method() === "POST" && req.url().includes("MID-1/chat/"));
  await page.getByLabel("Message", { exact: true }).fill("/find evidence");
  await page.getByLabel("Message", { exact: true }).press("Enter");
  await posted;
  const lateResponse = page.waitForResponse(response => response.request().method() === "POST" && response.url().includes("MID-1/chat/"));
  try {
    await page.evaluate(() => {
      history.pushState({}, "", "/chat/26-0002");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await expect(page.getByText("Second matter transcript.", { exact: true })).toBeVisible();
  } finally { release(); }
  await (await lateResponse).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeDisabled();
  await expect(page.getByText("First matter private excerpt.", { exact: true })).toHaveCount(0);
});

import { expect, test } from "@playwright/test";
import { fillLocalLogin } from "./support/deployment.js";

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
  const submit = await fillLocalLogin(page, username, "not-a-real-secret");
  await submit.click();
}

test("Microsoft sign-in preserves the destination and never submits local credentials", async ({ page }) => {
  const writes = await stubServer(page, { signedIn: null });
  const destination = "/drafting/26-0001/sessions/184/plan";
  await page.route("**/api/auth/office365/start/**", (route) =>
    route.fulfill({ json: { authUrl: "/mock-microsoft" } }),
  );
  await page.route("**/mock-microsoft", (route) => route.fulfill({ body: "Microsoft sign-in" }));
  await page.goto(destination);
  await expect(page.locator("input")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Admin portal" })).toHaveCount(0);
  const request = page.waitForRequest("**/api/auth/office365/start/**");
  await page.getByRole("button", { name: "Sign in with Microsoft" }).click();
  expect(new URL((await request).url()).searchParams.get("returnTo")).toBe(destination);
  await expect(page).toHaveURL(/\/mock-microsoft$/);
  expect(writes).toEqual([]);
});

test("closing local access clears the password and hides the admin link", async ({ page }) => {
  const writes = await stubServer(page, { signedIn: null });
  await page.goto("/");
  await fillLocalLogin(page, "ada", "not-a-real-secret");
  const toggle = page.getByRole("button", { name: "Local account or admin access" });
  await expect(page.getByRole("link", { name: "Admin portal" })).toBeVisible();
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("input")).toHaveCount(0);
  await toggle.click();
  await expect(page.getByLabel("Local password")).toHaveValue("");
  expect(writes).toEqual([]);
});

test("password sign-in waits for the initial session and CSRF handshake", async ({ page }) => {
  const writes = await stubServer(page, { signedIn: null, canOpen: () => true, wakeFailures: 0 });
  let releaseHandshake;
  const handshake = new Promise((resolve) => { releaseHandshake = resolve; });
  await page.route("**/api/auth/me/", async (route) => {
    await handshake;
    await route.fulfill({ json: { user: { isAuthenticated: false } } });
  });
  await page.goto("/");
  const submit = await fillLocalLogin(page, "ada", "not-a-real-secret");
  try {
    await expect(submit).toBeDisabled();
    await page.getByLabel("Local password").press("Enter");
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

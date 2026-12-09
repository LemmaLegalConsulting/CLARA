import { test, expect } from '@playwright/test';
import fs from 'node:fs';
const evidence = () => process.env.RESEARCH_EVIDENCE_DIR || test.info().outputDir;
function gate() { let release; const promise = new Promise(r => { release = r; }); return { promise, release }; }
async function setup(page, { initialHistoryGate = null } = {}) {
  const state = { posts: [], completedPosts: [], errors: [], unexpected: [], failHistory: false, failSend: false, historyGate: initialHistoryGate, answerGate: null };
  const transcripts = {
    11: [{ role: 'user', content: 'Synthetic A: repairs?' }, { role: 'assistant', content: 'Synthetic A saved answer.', usedAi: true, citations: [] }],
    22: [{ role: 'user', content: 'Synthetic B: depósito de garantía?' }, { role: 'assistant', content: 'Synthetic B: no matching sources.', usedAi: false, citations: [] }],
  };
  const threads = [{ id: 11, active: true, preview: 'Synthetic A' }, { id: 22, active: false, preview: 'Synthetic B' }];
  page.on('pageerror', e => state.errors.push(e.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== new URL(test.info().project.use.baseURL).origin) { state.unexpected.push(req.url()); return route.abort(); }
    if (!url.pathname.startsWith('/api/')) return route.continue();
    const path = url.pathname.slice(4), json = (body, status = 200) => route.fulfill({ status, json: body });
    if (path === '/auth/me/') return json({ user: { isAuthenticated: true, name: 'Synthetic Reviewer', username: 'synthetic', profile: {} } });
    if (path === '/bootstrap/') return json({ sources: [], modes: [], legalserverSave: {} });
    if (path === '/cases/') return json({ cases: [], meta: { total: 0 } });
    if (path === '/user-resources/') return json({ resources: [] });
    if (path === '/research/' && req.method() === 'GET') {
      const id = url.searchParams.get('threadId') || '11';
      const snapshot = structuredClone(transcripts[id]);
      if (state.historyGate) { const delay = state.historyGate; state.historyGate = null; delay.started = true; await delay.promise; delay.resumed = true; }
      if (state.failHistory) { state.failHistory = false; return json({ error: 'Synthetic history unavailable.' }, 503); }
      return json({ messages: snapshot, threads, threadId: Number(id), currentThreadId: 11 });
    }
    if (path === '/research/' && req.method() === 'DELETE') { transcripts[11] = []; return json({ ok: true }); }
    if (path === '/research/' && req.method() === 'POST') {
      const body = req.postDataJSON(); state.posts.push(body);
      if (state.answerGate) await state.answerGate.promise;
      if (state.failSend) { state.failSend = false; return json({ error: 'Synthetic send failed. Try again.' }, 503); }
      const answer = body.useAi ? `Synthetic A reply: ${body.query}` : '';
      if (body.useAi) transcripts[11].push({ role: 'user', content: body.query }, { role: 'assistant', content: answer, usedAi: true, citations: [] });
      // Server persistence can finish even if a reload abandoned the old request.
      state.completedPosts.push({ threadId: 11, query: body.query });
      return json({ answer, results: [], usedAi: body.useAi, threadId: 11, selectedSourceIds: [] });
    }
    if (path === '/author-profile/') return json({ profile: {} });
    if (path === '/templates/') return json({ templates: [] });
    if (path === '/triage/rubrics/') return json({ rubrics: [] });
    state.unexpected.push(`${req.method()} ${path}`); return json({});
  });
  await page.goto('/research/chats');
  if (!initialHistoryGate) await expect(page.getByLabel('Research conversation')).toContainText('Synthetic A saved answer.');
  return state;
}
const picker = page => page.getByRole('combobox', { name: 'Research chat threads' });
const transcript = page => page.getByLabel('Research conversation');
const status = (page, text) => page.getByRole('status').filter({ hasText: text });
async function screenshot(page, name) { fs.mkdirSync(evidence(), { recursive: true }); await page.screenshot({ path: `${evidence()}/${name}.png`, fullPage: true }); }
async function clean(state) { expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]); }

test('delayed answer stays in A while B is open; delayed history cannot replace it', async ({ page }) => {
  const s = await setup(page); s.answerGate = gate();
  await page.getByRole('textbox', { name: 'Research question' }).fill('Synthetic delayed question');
  await page.getByRole('button', { name: 'Ask sources with AI' }).click();
  await expect(status(page, 'Searching sources…')).toBeVisible();
  await expect(page.getByRole('button', { name: 'New chat', exact: true })).toBeDisabled();
  await picker(page).selectOption('22');
  await expect(transcript(page)).toContainText('Synthetic B:');
  await expect(transcript(page)).not.toContainText('Synthetic A');
  await expect(status(page, 'Searching sources…')).toHaveCount(0);
  await expect(page.getByRole('textbox', { name: 'Research question' })).toHaveAttribute('readonly', '');
  await screenshot(page, 'desktop-b-answer-in-flight');
  s.historyGate = gate(); const history = s.historyGate;
  await picker(page).selectOption('');
  await expect(status(page, 'Loading conversation…')).toBeVisible();
  await expect.poll(() => history.started).toBe(true);
  const answered = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/research/');
  s.answerGate.release();
  await answered;
  // Flush the response into React while history is still pending.
  await page.waitForFunction(() => !document.querySelector('.research-question textarea').value);
  history.release();
  await expect(transcript(page)).toContainText('Synthetic A reply: Synthetic delayed question');
  await expect(transcript(page)).not.toContainText('Synthetic B');
  await expect(status(page, 'AI wrote the answer')).toBeVisible();
  await screenshot(page, 'desktop-a-completed');
  expect(s.posts[0].threadId).toBe(11);
  await picker(page).selectOption('22');
  await expect(transcript(page)).toContainText('CLARA · no AI');
  await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
  await picker(page).selectOption('');
  await expect(transcript(page)).toContainText('Synthetic A reply:');
  await clean(s);
});

test('history retry and failed send retain the question; keyboard and no-AI status', async ({ page }) => {
  const s = await setup(page); s.failHistory = true;
  await picker(page).selectOption('22');
  await expect(page.getByRole('alert')).toContainText('Synthetic history unavailable.');
  const retry = page.getByRole('button', { name: 'Retry loading conversation' });
  await retry.focus(); await page.keyboard.press('Enter');
  await expect(picker(page)).toBeFocused();
  await expect(transcript(page)).toContainText('Synthetic B:');
  await picker(page).press('Home'); await picker(page).press('Enter'); await page.keyboard.press('Escape');
  await expect(transcript(page)).toContainText('Synthetic A saved');
  const question = page.getByRole('textbox', { name: 'Research question' });
  await question.fill('¿Qué fuentes hay? Synthetic retry.');
  s.failSend = true;
  await question.press('Tab'); await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toContainText('Synthetic send failed.');
  await expect(question).toHaveValue('¿Qué fuentes hay? Synthetic retry.');
  await expect(transcript(page)).not.toContainText('Synthetic retry.');
  await page.getByRole('button', { name: 'Ask sources with AI' }).press('Enter');
  await expect(status(page, 'AI wrote the answer')).toBeVisible();
  await page.getByRole('checkbox', { name: 'AI answer', exact: true }).uncheck();
  await question.fill('Synthetic deterministic lookup');
  await page.getByRole('button', { name: 'Search sources without AI' }).click();
  await expect(status(page, 'Searched without AI')).toBeVisible();
  expect(s.posts.at(-1).useAi).toBe(false);
  await screenshot(page, 'desktop-no-ai');
  await clean(s);
});

test('390px keyboard flow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  await picker(page).focus(); await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter'); await page.keyboard.press('Escape');
  await expect(transcript(page)).toContainText('Synthetic B: depósito');
  await screenshot(page, 'mobile-b');
  await picker(page).press('Home'); await picker(page).press('Enter'); await page.keyboard.press('Escape');
  await expect(transcript(page)).toContainText('Synthetic A');
  await page.getByRole('textbox', { name: 'Research question' }).fill('Synthetic keyboard question');
  await page.keyboard.press('Tab'); await page.keyboard.press('Enter');
  await expect(status(page, 'AI wrote the answer')).toBeVisible();
  await screenshot(page, 'mobile-a');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await clean(s);
});

test('changing next-answer mode preserves archived history', async ({ page }) => {
  await setup(page);
  await picker(page).selectOption('22');
  await expect(transcript(page)).toContainText('Synthetic B:');
  await page.getByRole('checkbox', { name: 'AI answer', exact: true }).uncheck();
  await expect(transcript(page)).toContainText('Synthetic B:');
});

test('loading history does not accept a draft it will discard', async ({ page }) => {
  const history = gate();
  await setup(page, { initialHistoryGate: history });
  await expect(status(page, 'Loading conversation…')).toBeVisible();
  const question = page.getByRole('textbox', { name: 'Research question' });
  try { await expect(question).not.toBeEditable(); }
  finally { history.release(); }
});

test('announced search status uses a persistent live region', async ({ page }) => {
  const s = await setup(page); s.answerGate = gate();
  // Save the actual pre-existing live-region nodes, not just their roles after rendering.
  await page.evaluate(() => { window.priorStatuses = [...document.querySelectorAll('[role="status"]')]; });
  await page.getByRole('textbox', { name: 'Research question' }).fill('Synthetic status');
  await page.getByRole('button', { name: 'Ask sources with AI' }).click();
  await expect(status(page, 'Searching sources…')).toBeVisible();
  try {
    expect(await page.evaluate(() => window.priorStatuses.some(n => n.isConnected && n.textContent.includes('Searching sources')))).toBe(true);
  } finally { s.answerGate.release(); }
});

test('390px axe audit', async ({ page }) => {
  test.skip(!process.env.RESEARCH_AXE_PATH, 'Set RESEARCH_AXE_PATH to a locally installed axe.min.js.');
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  fs.mkdirSync(evidence(), { recursive: true });
  await page.addScriptTag({ path: process.env.RESEARCH_AXE_PATH });
  const axe = await page.evaluate(() => window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } }));
  fs.writeFileSync(`${evidence()}/axe-mobile.json`, JSON.stringify(axe, null, 2));
  expect(axe.violations.map(v => ({ id: v.id, nodes: v.nodes.map(n => n.target) }))).toEqual([]);
});

test('clear leaves the next answer visible and history disclosure is keyboard accessible', async ({ page }) => {
  const s = await setup(page);
  page.once('dialog', dialog => dialog.accept());
  await page.getByRole('button', { name: 'Clear', exact: true }).click();
  await expect(transcript(page)).toBeHidden();
  await expect(page.getByRole('button', { name: 'History', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'History', exact: true })).toHaveAttribute('aria-expanded', 'false');
  await page.getByRole('textbox', { name: 'Research question' }).fill('Synthetic after clear');
  await page.getByRole('button', { name: 'Ask sources with AI' }).click();
  await expect(transcript(page)).toContainText('Synthetic A reply: Synthetic after clear');
  const disclosure = page.getByRole('button', { name: 'History', exact: true });
  await expect(disclosure).toHaveAttribute('aria-expanded', 'true');
  await disclosure.press('Enter');
  await expect(transcript(page)).toBeHidden();
  await expect(page.getByRole('button', { name: 'History', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(transcript(page)).toBeVisible();
  await transcript(page).focus();
  await expect(transcript(page)).toBeFocused();
  await clean(s);
});

for (const fails of [false, true]) {
  test(`a delayed ${fails ? 'failure' : 'answer'} settles while B stays open`, async ({ page }) => {
    const s = await setup(page); s.answerGate = gate(); s.failSend = fails;
    await page.getByRole('textbox', { name: 'Research question' }).fill('Synthetic away question');
    await page.getByRole('button', { name: 'Ask sources with AI' }).click();
    await expect(status(page, 'Searching sources…')).toBeVisible();
    await picker(page).selectOption('22');
    await expect(transcript(page)).toContainText('Synthetic B:');
    await picker(page).focus();
    const answered = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/research/');
    s.answerGate.release(); await answered;
    await expect(picker(page)).toBeFocused();
    await expect(transcript(page)).not.toContainText('Synthetic away');
    await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
    await screenshot(page, fails ? 'b-after-a-failure' : 'b-after-a-answer');
    await picker(page).selectOption('');
    if (fails) {
      await expect(page.getByRole('alert')).toContainText('Synthetic send failed.');
      await expect(page.getByRole('textbox', { name: 'Research question' })).toHaveValue('Synthetic away question');
      await page.getByRole('button', { name: 'Ask sources with AI' }).click();
    }
    await expect(transcript(page)).toContainText('Synthetic A reply: Synthetic away question');
    await expect(transcript(page)).not.toContainText('Synthetic B:');
    await clean(s);
  });
}

test('thread picker contrast is measured beneath its decorative SVG', async ({ page }) => {
  test.skip(!process.env.RESEARCH_AXE_PATH, 'Set RESEARCH_AXE_PATH to a locally installed axe.min.js.');
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  fs.mkdirSync(evidence(), { recursive: true });
  await page.addScriptTag({ path: process.env.RESEARCH_AXE_PATH });
  const measurements = [];
  for (const focused of [false, true]) {
    if (focused) { await picker(page).focus(); await page.keyboard.press('Tab'); await page.keyboard.press('Shift+Tab'); }
    const styles = await picker(page).evaluate(el => {
      const s = getComputedStyle(el);
      return Object.fromEntries(['color', 'backgroundColor', 'backgroundImage', 'backgroundSize', 'backgroundPosition', 'backgroundRepeat', 'paddingLeft', 'paddingRight', 'fontSize', 'fontWeight', 'opacity', 'outlineColor', 'outlineStyle', 'outlineWidth', 'boxShadow'].map(k => [k, s[k]]));
    });
    const buffer = await picker(page).screenshot({ path: `${evidence()}/picker-${focused ? 'focused' : 'normal'}.png` });
    const pixels = await page.evaluate(async data => {
      const img = new Image(); img.src = data; await img.decode();
      const canvas = document.createElement('canvas'); canvas.width = img.width; canvas.height = img.height;
      const ctx = canvas.getContext('2d'); ctx.drawImage(img, 0, 0);
      const bytes = ctx.getImageData(0, 0, img.width, img.height).data;
      const counts = new Map();
      for (let i = 0; i < bytes.length; i += 4) {
        const key = [...bytes.slice(i, i + 4)].join(','); counts.set(key, (counts.get(key) || 0) + 1);
      }
      return { width: img.width, height: img.height, colors: [...counts].sort((a,b) => b[1]-a[1]).slice(0,12) };
    }, `data:image/png;base64,${buffer.toString('base64')}`);
    const rgb = color => color.match(/[\d.]+/g).slice(0,3).map(Number);
    const luminance = color => rgb(color).map(v => { const c = v/255; return c <= 0.04045 ? c/12.92 : ((c+0.055)/1.055)**2.4; }).reduce((sum,c,i) => sum+c*[0.2126,0.7152,0.0722][i],0);
    const contrast = (a,b) => (Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
    const measurement = { focused, styles, pixels, textContrast: contrast(styles.color, styles.backgroundColor), outlineContrastAgainstWhite: contrast(styles.outlineColor, 'rgb(255,255,255)') };
    measurements.push(measurement);
    expect(styles.opacity).toBe('1');
    expect(measurement.textContrast).toBeGreaterThanOrEqual(4.5);
    expect(pixels.colors.some(([color]) => color === [...rgb(styles.backgroundColor),255].join(','))).toBe(true);
    expect(pixels.colors.some(([color]) => color === [...rgb(styles.color),255].join(','))).toBe(true);
    if (focused) { expect(styles.outlineStyle).toBe('solid'); expect(parseFloat(styles.outlineWidth)).toBeGreaterThanOrEqual(2); expect(measurement.outlineContrastAgainstWhite).toBeGreaterThanOrEqual(3); }
  }
  const originalAxe = await page.evaluate(() => window.axe.run('select[aria-label="Research chat threads"]', { runOnly: ['color-contrast'] }));
  // Diagnostic only: remove the decorative image, then restore it before any screenshot.
  await picker(page).evaluate(el => { el.style.backgroundImage = 'none'; });
  const withoutArrowAxe = await page.evaluate(() => window.axe.run('select[aria-label="Research chat threads"]', { runOnly: ['color-contrast'] }));
  await picker(page).evaluate(el => { el.style.removeProperty('background-image'); });
  fs.writeFileSync(`${evidence()}/picker-contrast.json`, JSON.stringify({ measurements, originalAxe, withoutArrowAxe }, null, 2));
  await screenshot(page, 'mobile-picker-focus');
  await clean(s);
});

test('collapsed history reveals the new answer and keyboard focus stays usable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page); s.answerGate = gate();
  await page.getByRole('button', { name: 'History', exact: true }).press('Enter');
  const question = page.getByRole('textbox', { name: 'Research question' });
  await question.fill('Synthetic collapsed history question');
  await question.press('Tab');
  await expect(page.getByRole('button', { name: 'Ask sources with AI' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(status(page, 'Searching sources…')).toBeVisible();
  const focusedElement = () => page.evaluate(() => ({ tag: document.activeElement.tagName, text: document.activeElement.textContent?.slice(0,80), className: document.activeElement.className, disabled: document.activeElement.disabled, focusVisible: document.activeElement.matches(':focus-visible') }));
  const during = await focusedElement();
  s.answerGate.release();
  await expect(status(page, 'AI wrote the answer')).toBeVisible();
  const after = await focusedElement();
  const historyVisible = await transcript(page).isVisible();
  await screenshot(page, 'mobile-keyboard-completion');
  await page.keyboard.press('Tab');
  const next = await focusedElement();
  await screenshot(page, 'mobile-keyboard-next-tab');
  await page.keyboard.press('Shift+Tab');
  await expect(question).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('summary').filter({ hasText: 'Search options' })).toBeFocused();
  fs.writeFileSync(`${evidence()}/keyboard-focus.json`, JSON.stringify({ during, after, next, historyVisible }, null, 2));
  expect(historyVisible).toBe(true);
  expect(after.tag).toBe('TEXTAREA');
  expect(after.focusVisible).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await clean(s);
});

test('AGY finding: selecting another chat reveals its history', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  const historyButton = page.getByRole('button', { name: 'History', exact: true });
  await historyButton.press('Enter');
  await expect(transcript(page)).toBeHidden();
  await picker(page).focus();
  await picker(page).selectOption('22');
  await expect(page).toHaveURL(/\/research\/chats\/22$/);
  await expect(historyButton).toBeEnabled();
  const archived = { selected: await picker(page).inputValue(), expanded: await historyButton.getAttribute('aria-expanded'), visible: await transcript(page).isVisible(), text: await transcript(page).textContent(), pickerFocused: await picker(page).evaluate(el => el === document.activeElement) };
  await screenshot(page, 'collapsed-a-open-b');
  // Explicitly collapse B before returning to A, regardless of the first outcome.
  if (await historyButton.getAttribute('aria-expanded') === 'false') await historyButton.press('Enter');
  await historyButton.press('Enter');
  await expect(transcript(page)).toBeHidden();
  await picker(page).focus();
  await picker(page).selectOption('');
  await expect(page).toHaveURL(/\/research\/chats$/);
  await expect(historyButton).toBeEnabled();
  const current = { selected: await picker(page).inputValue(), expanded: await historyButton.getAttribute('aria-expanded'), visible: await transcript(page).isVisible(), text: await transcript(page).textContent(), pickerFocused: await picker(page).evaluate(el => el === document.activeElement) };
  await screenshot(page, 'collapsed-b-open-a');
  fs.writeFileSync(`${evidence()}/history-switch.json`, JSON.stringify({ archived, current }, null, 2));
  expect.soft(archived.visible, 'Opening B must reveal B history').toBe(true);
  expect.soft(current.visible, 'Returning to A must reveal A history').toBe(true);
  expect.soft(archived.pickerFocused).toBe(true);
  expect.soft(current.pickerFocused).toBe(true);
  expect(archived.text).not.toContain('Synthetic A');
  expect(current.text).not.toContain('Synthetic B');
  await clean(s);
});

test('AGY finding: failed follow-up does not reannounce earlier success', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  const question = page.getByRole('textbox', { name: 'Research question' });
  await question.fill('Synthetic first successful question');
  await page.getByRole('button', { name: 'Ask sources with AI' }).click();
  await expect(status(page, 'AI wrote the answer')).toContainText('Synthetic first successful question');
  await page.evaluate(() => {
    window.followupStatusNode = [...document.querySelectorAll('[role="status"]')].find(el => el.textContent.includes('AI wrote the answer'));
    window.followupStatusChanges = [];
    window.followupObserver = new MutationObserver(() => window.followupStatusChanges.push(window.followupStatusNode.textContent));
    window.followupObserver.observe(window.followupStatusNode, { childList: true, subtree: true, characterData: true });
  });
  s.failSend = true; s.answerGate = gate();
  await question.fill('Synthetic second question fails');
  await question.press('Tab'); await page.keyboard.press('Enter');
  await expect(status(page, 'Searching sources…')).toBeVisible();
  await expect(question).not.toBeEditable();
  await screenshot(page, 'followup-pending');
  s.answerGate.release();
  await expect(page.getByRole('alert')).toContainText('Synthetic send failed. Try again.');
  await expect(question).toBeEditable();
  await screenshot(page, 'followup-failed');
  const observed = await page.evaluate(() => {
    window.followupObserver.disconnect();
    return { mutations: window.followupStatusChanges, finalStatus: window.followupStatusNode.textContent, sameNodeConnected: window.followupStatusNode.isConnected, alert: document.querySelector('[role="alert"]').textContent };
  });
  observed.draft = await question.inputValue();
  observed.transcript = await transcript(page).textContent();
  fs.writeFileSync(`${evidence()}/followup-status.json`, JSON.stringify(observed, null, 2));
  expect.soft(observed.finalStatus).toBe('');
  expect.soft(observed.mutations.some(text => text.includes('AI wrote the answer'))).toBe(false);
  expect(observed.sameNodeConnected).toBe(true);
  expect(observed.draft).toBe('Synthetic second question fails');
  expect(observed.transcript).toContain('Synthetic A reply: Synthetic first successful question');
  expect(observed.transcript).not.toContain('Synthetic second question fails');
  await clean(s);
});

test('reload B while A is pending restores B and later reads A once', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page); s.answerGate = gate();
  const query = 'Synthetic reply across page reload';
  const observations = {};
  const snapshot = () => page.evaluate(() => {
    const select = document.querySelector('select[aria-label="Research chat threads"]');
    const active = document.activeElement;
    return { url: location.pathname, selected: select.value, selectedLabel: select.selectedOptions[0].textContent, transcript: document.querySelector('[aria-label="Research conversation"]').textContent, focus: { tag: active.tagName, label: active.getAttribute('aria-label'), picker: active === select }, statuses: [...document.querySelectorAll('[role="status"]')].map(el => el.textContent) };
  });
  const tabToPicker = async () => {
    // A real reload may reset focus. Verify it is reachable from that actual state.
    for (let i = 0; i < 30; i++) {
      if (await picker(page).evaluate(el => el === document.activeElement)) return;
      await page.keyboard.press('Tab');
    }
    await expect(picker(page)).toBeFocused();
  };
  try {
    await page.getByRole('textbox', { name: 'Research question' }).fill(query);
    await page.getByRole('button', { name: 'Ask sources with AI' }).click();
    await expect(status(page, 'Searching sources…')).toBeVisible();
    await expect.poll(() => s.posts.length).toBe(1);
    expect(s.posts[0].threadId).toBe(11);
    await picker(page).selectOption('22');
    await expect(transcript(page)).toContainText('Synthetic B: depósito');
    await expect(picker(page)).toHaveValue('22');
    observations.beforeReload = await snapshot();
    await page.evaluate(() => { window.researchReloadMarker = 'old-document'; });
    await page.reload();
    expect(await page.evaluate(() => window.researchReloadMarker)).toBeUndefined();
    await expect(page).toHaveURL(/\/research\/chats\/22$/);
    await expect(transcript(page)).toContainText('Synthetic B: depósito');
    await expect(picker(page)).toHaveValue('22');
    await expect(page.getByRole('textbox', { name: 'Research question' })).toHaveAttribute('readonly', '');
    observations.afterReload = await snapshot();
    expect(s.completedPosts).toHaveLength(0);
    await tabToPicker();
    observations.beforeCompletion = await snapshot();
    s.answerGate.release();
    await expect.poll(() => s.completedPosts.length).toBe(1);
    // Let any queued browser work run after the old document's request settles.
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expect(picker(page)).toHaveValue('22');
    await expect(picker(page)).toBeFocused();
    await expect(transcript(page)).toContainText('Synthetic B: no matching sources.');
    await expect(transcript(page)).not.toContainText('Synthetic A');
    await expect(transcript(page)).not.toContainText(query);
    await expect(status(page, 'Searching sources…')).toHaveCount(0);
    await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
    await expect(page.getByRole('alert')).toHaveCount(0);
    observations.afterCompletion = await snapshot();
    expect(observations.afterCompletion.transcript).toBe(observations.beforeReload.transcript);
    await screenshot(page, 'reloaded-b-after-a-completes');
    await picker(page).press('Home'); await picker(page).press('Enter'); await page.keyboard.press('Escape');
    await expect(page).toHaveURL(/\/research\/chats$/);
    await expect(picker(page)).toHaveValue('');
    await expect(transcript(page)).toContainText(`Synthetic A reply: ${query}`);
    await expect(transcript(page)).not.toContainText('Synthetic B:');
    await expect(transcript(page).locator('.research-message.assistant').filter({ hasText: query })).toHaveCount(1);
    await expect(transcript(page).locator('.research-message.user').filter({ hasText: query })).toHaveCount(1);
    await expect(picker(page)).toBeFocused();
    observations.currentA = await snapshot();
    expect(observations.currentA.selectedLabel).toBe('Current chat');
    expect(s.posts).toHaveLength(1);
    await screenshot(page, 'current-a-after-b-reload');
    fs.writeFileSync(`${evidence()}/reload-state.json`, JSON.stringify({ ...observations, posts: s.posts, serverCompletions: s.completedPosts }, null, 2));
    await clean(s);
  } finally { s.answerGate.release(); }
});

test('keyboard composer path keeps delayed errors and live status with their thread', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page); s.answerGate = gate(); s.failSend = true;
  const question = page.getByRole('textbox', { name: 'Research question' });
  const history = page.getByRole('button', { name: 'History', exact: true });
  const newChat = page.getByRole('button', { name: 'New chat', exact: true });
  const clear = page.getByRole('button', { name: 'Clear', exact: true });
  const ai = page.getByRole('checkbox', { name: 'AI answer', exact: true });
  const options = page.locator('summary').filter({ hasText: 'Search options' });
  const observations = { tabOrder: [] };
  const snapshot = () => page.evaluate(() => {
    const active = document.activeElement;
    const input = document.querySelector('.research-question textarea');
    return { thread: document.querySelector('select[aria-label="Research chat threads"]').value, draft: input.value, readOnly: input.readOnly, focus: { tag: active.tagName, name: active.getAttribute('aria-label') || active.labels?.[0]?.textContent.trim() || active.textContent.trim().slice(0,100), visible: active.matches(':focus-visible') }, statuses: [...document.querySelectorAll('[role="status"]')].map(el => el.textContent), alerts: [...document.querySelectorAll('[role="alert"]')].map(el => el.textContent) };
  });
  const step = async (key, target) => {
    await page.keyboard.press(key);
    await expect(target).toBeFocused();
    observations.tabOrder.push({ key, ...await snapshot() });
  };
  await page.evaluate(() => {
    window.threadLiveNodes = [...document.querySelectorAll('[role="status"]')];
    window.threadLiveChanges = [];
    window.threadLiveObserver = new MutationObserver(() => {
      const entry = { thread: document.querySelector('select[aria-label="Research chat threads"]')?.value, statuses: window.threadLiveNodes.map(el => el.textContent), alerts: [...document.querySelectorAll('[role="alert"]')].map(el => el.textContent) };
      if (JSON.stringify(entry) !== JSON.stringify(window.threadLiveChanges.at(-1))) window.threadLiveChanges.push(entry);
    });
    window.threadLiveObserver.observe(document.querySelector('main'), { childList: true, subtree: true, characterData: true });
  });
  try {
    await question.fill('Synthetic keyboard retry after thread switch');
    await question.press('Tab'); await page.keyboard.press('Enter');
    await expect(status(page, 'Searching sources…')).toBeVisible();
    await picker(page).focus();
    await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter'); await page.keyboard.press('Escape');
    await expect(picker(page)).toHaveValue('22');
    await expect(transcript(page)).toContainText('Synthetic B: depósito');
    await expect(newChat).toBeDisabled(); await expect(clear).toBeDisabled();
    await step('Tab', history);
    await step('Tab', transcript(page));
    await step('Tab', ai);
    await step('Tab', options);
    await step('Tab', question);
    await expect(question).toHaveAttribute('readonly', '');
    await expect(question).toHaveValue('');
    observations.bPending = await snapshot();
    const failed = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/research/');
    s.answerGate.release(); await failed;
    // Enabled New chat confirms the failed pending turn has settled in React.
    await expect(newChat).toBeEnabled();
    await expect(question).toBeFocused();
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(status(page, 'Searching sources…')).toHaveCount(0);
    await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
    await expect(transcript(page)).not.toContainText('Synthetic keyboard retry');
    observations.bAfterFailure = await snapshot();
    await screenshot(page, 'b-readonly-composer-after-a-failure');
    await step('Shift+Tab', options);
    await step('Shift+Tab', ai);
    await step('Shift+Tab', transcript(page));
    await step('Shift+Tab', newChat);
    await step('Shift+Tab', history);
    await step('Shift+Tab', picker(page));
    await page.keyboard.press('Home'); await page.keyboard.press('Enter'); await page.keyboard.press('Escape');
    await expect(picker(page)).toHaveValue('');
    await expect(page.getByRole('alert')).toHaveText('Synthetic send failed. Try again.');
    await expect(picker(page)).toBeFocused();
    await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
    await step('Tab', history);
    await step('Tab', newChat);
    await step('Tab', clear);
    await step('Tab', transcript(page));
    await step('Tab', ai);
    await step('Tab', options);
    await step('Tab', question);
    await expect(question).toBeEditable();
    await expect(question).toHaveValue('Synthetic keyboard retry after thread switch');
    observations.aErrorComposer = await snapshot();
    await screenshot(page, 'a-composer-with-own-error');
    await step('Tab', page.getByRole('button', { name: 'Ask sources with AI' }));
    s.answerGate = gate();
    await page.keyboard.press('Enter');
    await expect(status(page, 'Searching sources…')).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(question).toBeFocused();
    observations.aRetryPending = await snapshot();
    s.answerGate.release();
    await expect(status(page, 'AI wrote the answer')).toContainText('Synthetic keyboard retry after thread switch');
    await expect(question).toBeFocused();
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(transcript(page)).toContainText('Synthetic A reply: Synthetic keyboard retry after thread switch');
    observations.aRetryComplete = await snapshot();
    observations.live = await page.evaluate(() => {
      window.threadLiveObserver.disconnect();
      return { persistent: window.threadLiveNodes.every(el => el.isConnected && el.getAttribute('aria-atomic') === 'true'), changes: window.threadLiveChanges };
    });
    expect(observations.live.persistent).toBe(true);
    expect(observations.live.changes.filter(entry => entry.thread === '22').every(entry => !entry.alerts.length && !entry.statuses.some(text => /Searching sources|AI wrote the answer/.test(text)))).toBe(true);
    expect(observations.live.changes.some(entry => entry.thread === '' && entry.alerts.includes('Synthetic send failed. Try again.'))).toBe(true);
    expect(s.posts).toHaveLength(2);
    expect(s.posts.every(post => post.threadId === 11)).toBe(true);
    fs.writeFileSync(`${evidence()}/keyboard-context.json`, JSON.stringify(observations, null, 2));
    await clean(s);
  } finally { s.answerGate.release(); }
});

test('Back and Forward cancel stale history and retry without crossing thread contents', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  const answer = gate(), canceled = gate(), retried = gate();
  const query = 'Synthetic navigation ownership';
  const snapshots = [];
  const snapshot = async label => snapshots.push(await page.evaluate(label => ({
    label, path: location.pathname,
    selected: document.querySelector('[aria-label="Research chat threads"]').value,
    transcript: document.querySelector('[aria-label="Research conversation"]').textContent,
    question: document.querySelector('.research-question textarea').value,
    statuses: [...document.querySelectorAll('[role="status"]')].map(el => el.textContent),
    focus: document.activeElement.getAttribute('aria-label'),
  }), label));
  s.answerGate = answer;
  try {
    await page.getByRole('textbox', { name: 'Research question' }).fill(query);
    await page.getByRole('button', { name: 'Ask sources with AI' }).click();
    await expect.poll(() => s.posts.length).toBe(1);
    s.historyGate = canceled;
    await picker(page).focus();
    await picker(page).selectOption('22');
    await expect.poll(() => canceled.started).toBe(true);
    await expect(status(page, 'Loading conversation')).toBeVisible();
    await expect(transcript(page)).not.toContainText(query);
    await page.goBack();
    await expect(transcript(page)).toContainText(query);
    canceled.release();
    await expect.poll(() => canceled.resumed).toBe(true);
    // Revisit B through browser history, fail its read, and cancel a keyboard retry.
    s.failHistory = true;
    await page.goForward();
    await expect(page.getByRole('alert')).toContainText('Synthetic history unavailable.');
    s.historyGate = retried;
    await page.getByRole('button', { name: 'Retry loading conversation' }).press('Enter');
    await expect.poll(() => retried.started).toBe(true);
    await expect(picker(page)).toBeFocused();
    await page.goBack();
    await expect(transcript(page)).toContainText(query);
    retried.release();
    await expect.poll(() => retried.resumed).toBe(true);
    const response = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/research/');
    answer.release();
    await response;
    await expect(transcript(page)).toContainText(`Synthetic A reply: ${query}`);
    await expect(picker(page)).toHaveValue('');
    await expect(picker(page)).toBeFocused();
    await expect(transcript(page)).not.toContainText('Synthetic B');
    await expect(page.getByRole('alert')).toHaveCount(0);
    await snapshot('A after canceled reads and completed answer');
    await screenshot(page, 'back-a-after-canceled-retry');
    await page.goForward();
    await expect(transcript(page)).toContainText('Synthetic B: depósito de garantía?');
    await expect(transcript(page)).toContainText('Synthetic B: no matching sources.');
    await expect(transcript(page)).not.toContainText('Synthetic A');
    await expect(transcript(page)).not.toContainText(query);
    await expect(page.getByRole('textbox', { name: 'Research question' })).toHaveValue('');
    await expect(picker(page)).toHaveValue('22');
    await expect(picker(page)).toBeFocused();
    await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
    await expect(status(page, 'Searching sources')).toHaveCount(0);
    await snapshot('B after Forward');
    await screenshot(page, 'forward-b-after-canceled-retry');
    await page.goBack();
    await expect(transcript(page).locator('.research-message.user').filter({ hasText: query })).toHaveCount(1);
    await expect(transcript(page).locator('.research-message.assistant').filter({ hasText: query })).toHaveCount(1);
    await expect(transcript(page)).not.toContainText('Synthetic B');
    expect(s.posts).toHaveLength(1);
    expect(s.posts[0].threadId).toBe(11);
    await clean(s);
    fs.writeFileSync(`${evidence()}/navigation-state.json`, JSON.stringify({ snapshots, posts: s.posts, errors: s.errors, unexpected: s.unexpected }, null, 2));
  } finally { canceled.release(); retried.release(); answer.release(); }
});

test('rapid thread switches ignore out-of-order valid history while A answers', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const s = await setup(page);
  const answer = gate(), oldB = gate(), oldA = gate();
  const query = 'Synthetic rapid switch question';
  s.answerGate = answer;
  try {
    await page.getByRole('textbox', { name: 'Research question' }).fill(query);
    await page.getByRole('button', { name: 'Ask sources with AI' }).click();
    await expect.poll(() => s.posts.length).toBe(1);
    await picker(page).focus();
    s.historyGate = oldB;
    await picker(page).selectOption('22');
    await expect.poll(() => oldB.started).toBe(true);
    s.historyGate = oldA;
    await picker(page).selectOption('');
    await expect.poll(() => oldA.started).toBe(true);
    // No history response has resolved during B -> A -> B; latest B resolves first.
    await picker(page).selectOption('22');
    await expect(transcript(page)).toContainText('Synthetic B: no matching sources.');
    const expectedB = await transcript(page).textContent();
    const checkB = async () => {
      await expect(picker(page)).toHaveValue('22');
      await expect(picker(page)).toBeFocused();
      await expect(transcript(page)).toHaveText(expectedB);
      await expect(page.getByRole('textbox', { name: 'Research question' })).toHaveValue('');
      await expect(status(page, 'Searching sources')).toHaveCount(0);
      await expect(status(page, 'AI wrote the answer')).toHaveCount(0);
      await expect(page.getByRole('alert')).toHaveCount(0);
    };
    // Release valid snapshots in reverse request order, including the wrong thread.
    oldA.release(); await expect.poll(() => oldA.resumed).toBe(true);
    await checkB();
    oldB.release(); await expect.poll(() => oldB.resumed).toBe(true);
    await checkB();
    const response = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/research/');
    answer.release(); await response;
    await checkB();
    await screenshot(page, 'rapid-switch-b-after-reversed-responses');
    await picker(page).selectOption('');
    await expect(transcript(page)).toContainText(`Synthetic A reply: ${query}`);
    await expect(transcript(page)).not.toContainText('Synthetic B');
    await expect(transcript(page).locator('.research-message.user').filter({ hasText: query })).toHaveCount(1);
    await expect(transcript(page).locator('.research-message.assistant').filter({ hasText: query })).toHaveCount(1);
    await expect(picker(page)).toBeFocused();
    expect(s.posts).toHaveLength(1);
    expect(s.posts[0].threadId).toBe(11);
    await screenshot(page, 'rapid-switch-a-answer-once');
    fs.writeFileSync(`${evidence()}/rapid-switch.json`, JSON.stringify({
      requestOrder: ['B delayed', 'A delayed', 'B immediate'],
      releaseOrder: ['B immediate', 'A delayed', 'B delayed', 'A answer'],
      bTranscript: expectedB, aTranscript: await transcript(page).textContent(),
      selected: await picker(page).inputValue(), posts: s.posts,
      errors: s.errors, unexpected: s.unexpected,
    }, null, 2));
    await clean(s);
  } finally { oldB.release(); oldA.release(); answer.release(); }
});

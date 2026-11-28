// End-to-end tests against the compose test stack:
//   docker compose -p tpl-fastapi-ai-agent-hub -f compose.yaml -f compose.test.yaml up -d --wait
// The app (15600) talks to the OpenAI-compatible stub (15650); app-nokey (15601) has no key.
// Run: npm test   (BASE_URL / NOKEY_URL / STUB_URL override the defaults)
"use strict";

const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const BASE_URL = process.env.BASE_URL || "http://localhost:15600";
const NOKEY_URL = process.env.NOKEY_URL || "http://localhost:15601";
const STUB_URL = process.env.STUB_URL || "http://localhost:15650/v1";
const ROOT = path.resolve(__dirname, "..");
const SHOTS = path.join(ROOT, "docs", "screenshots");
const FIXTURES = path.join(__dirname, "fixtures");
const VIEWPORT = { width: 1280, height: 800 };
const PASSWORD = "e2e-password-123";

let browser;

async function newPage(colorScheme = "light", baseURL = BASE_URL) {
  const context = await browser.newContext({ viewport: VIEWPORT, colorScheme, baseURL });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (err) => errors.push(err));
  page.on("console", (msg) => {
    if (msg.type() === "error" && !/status of 4\d\d|status of 503/.test(msg.text())) {
      errors.push(msg.text());
    }
  });
  page.jsErrors = errors;
  return page;
}

async function open(page) {
  await page.goto("/");
  await page.waitForSelector("body[data-ready=true]");
}

function uniqueEmail() {
  return `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;
}

async function register(page, name = "E2E Tester") {
  await page.getByRole("tab", { name: "Create account" }).click();
  await page.getByLabel("Display name").fill(name);
  await page.locator("#register-email").fill(uniqueEmail());
  await page.locator("#register-password").fill(PASSWORD);
  await page.locator("#register-form").getByRole("button", { name: "Create account" }).click();
  await page.getByRole("heading", { name: "Documents", exact: true }).waitFor();
}

function docItem(page, title) {
  return page.locator("#doc-list li.doc", { has: page.locator(".doc-title", { hasText: title }) });
}

async function waitReady(page, title) {
  await docItem(page, title).locator('.badge[data-status="ready"]').waitFor({ timeout: 20000 });
}

async function ask(page, question) {
  const before = await page.locator("#messages li.msg-assistant").count();
  await page.getByLabel("Ask a question about your documents").fill(question);
  await page.getByRole("button", { name: "Send" }).click();
  const answer = page.locator("#messages li.msg-assistant").nth(before);
  await answer.waitFor();
  return answer;
}

async function waitAnswered(answer) {
  await answer.locator(".msg-body:not(.streaming)").waitFor({ timeout: 20000 });
  await answer.page().waitForFunction((el) => !el.hasAttribute("aria-busy"), await answer.elementHandle());
}

before(async () => {
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
});

test("health reports db, pgvector and the LLM (stub) as ok", async () => {
  const res = await fetch(`${BASE_URL}/health`);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), {
    status: "ok",
    checks: { db: "ok", vector: "ok", llm: "ok" },
  });
  assert.equal(res.headers.get("cache-control"), "no-store");
  const nokey = await (await fetch(`${NOKEY_URL}/health`)).json();
  assert.equal(nokey.status, "ok");
  assert.equal(nokey.checks.llm, "not_configured");
});

test("landing page in light and dark mode", async () => {
  for (const scheme of ["light", "dark"]) {
    const page = await newPage(scheme);
    await open(page);
    await page.getByRole("heading", { level: 1, name: "Chat with your documents" }).waitFor();
    assert.equal(await page.locator("#brand-name").textContent(), "Syncbay");
    assert.equal(await page.locator("#llm-banner").isHidden(), true);
    await page.screenshot({ path: path.join(SHOTS, `home-${scheme}.png`) });
    assert.deepEqual(page.jsErrors, []);
    await page.context().close();
  }
});

test("register, upload md + pdf, streamed cited answers, delete removes the source", async () => {
  const page = await newPage("light");
  await open(page);
  await register(page);

  // the seeded "Getting started" document is indexed for every new account
  await waitReady(page, "Getting started");

  await page.locator("#upload-input").setInputFiles(path.join(FIXTURES, "orbital-garden.md"));
  await docItem(page, "Orbital garden handbook").waitFor();
  await page.locator("#upload-input").setInputFiles(path.join(FIXTURES, "lighthouse-log.pdf"));
  await docItem(page, "lighthouse log").waitFor();
  await waitReady(page, "Orbital garden handbook");
  await waitReady(page, "lighthouse log");
  assert.match(await docItem(page, "lighthouse log").locator(".doc-meta").textContent(), /2 chunks/);

  // tokens stream in: the answer grows while the cursor is shown, then sources arrive
  const answer = await ask(page, "How often are the hydroponic racks on the orbital garden watered?");
  const body = answer.locator(".msg-body");
  await page.waitForFunction((el) => el.textContent.length > 0, await body.elementHandle());
  const partial = (await body.textContent()).length;
  const streamingSeen = await body.evaluate((el) => el.classList.contains("streaming"));
  await waitAnswered(answer);
  const full = await body.textContent();
  assert.ok(streamingSeen, "answer was still streaming when the first tokens appeared");
  assert.ok(full.length > partial, `answer grew while streaming (${partial} -> ${full.length})`);
  assert.match(full, /recycled condensate every six hours/);
  assert.match(full, /\[1\]/);
  const chips = answer.locator(".source-chip");
  assert.match(await chips.first().textContent(), /Orbital garden handbook/);
  await chips.first().click();
  assert.match(await answer.locator(".source-detail").textContent(), /Watering/);
  // the chat got its title from the first question
  await page.getByRole("heading", { level: 1, name: /How often are the hydroponic/ }).waitFor();

  const pdfAnswer = await ask(page, "When is the lighthouse beacon lens polished?");
  await waitAnswered(pdfAnswer);
  assert.match(await pdfAnswer.locator(".msg-body").textContent(), /vinegar every Tuesday/);
  assert.match(await pdfAnswer.locator(".source-chip").first().textContent(), /lighthouse log/);
  await page.screenshot({ path: path.join(SHOTS, "chat.png") });

  // delete the markdown document: it is no longer retrieved
  page.once("dialog", (dialog) => dialog.accept());
  await docItem(page, "Orbital garden handbook").getByRole("button", { name: /Delete/ }).click();
  await docItem(page, "Orbital garden handbook").waitFor({ state: "detached" });
  const after = await ask(page, "How often are the hydroponic racks on the orbital garden watered?");
  await waitAnswered(after);
  const afterText = await after.locator(".msg-body").textContent();
  assert.doesNotMatch(afterText, /condensate/);
  const titles = await after.locator(".source-chip").allTextContents();
  assert.ok(titles.every((t) => !/Orbital garden/.test(t)), `no deleted source: ${titles}`);

  // history survives a reload
  await page.reload();
  await page.waitForSelector("body[data-ready=true]");
  assert.equal(await page.locator("#messages li.msg-assistant").count(), 3);
  assert.deepEqual(page.jsErrors, []);
  await page.context().close();
});

test("validation errors are shown", async () => {
  const page = await newPage("light");
  await open(page);
  await page.getByRole("tab", { name: "Create account" }).click();
  await page.locator("#register-email").fill("not-an-email");
  await page.locator("#register-password").fill("short");
  await page.locator("#register-form").getByRole("button", { name: "Create account" }).click();
  const error = page.locator("#register-error");
  await error.waitFor({ state: "visible" });
  assert.match(await error.textContent(), /email/);
  assert.match(await error.textContent(), /password/);
  assert.equal(await page.locator("#register-password").getAttribute("aria-invalid"), "true");

  await page.locator("#register-email").fill(uniqueEmail());
  await page.locator("#register-password").fill(PASSWORD);
  await page.locator("#register-form").getByRole("button", { name: "Create account" }).click();
  await page.getByRole("heading", { name: "Documents", exact: true }).waitFor();
  await page.locator("#upload-input").setInputFiles({
    name: "malware.exe",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("MZ"),
  });
  await page.locator("#upload-error").getByText("Unsupported file type").waitFor();
  await page.getByLabel("Ask a question about your documents").fill("   ");
  await page.getByRole("button", { name: "Send" }).click();
  await page.locator("#ask-error").getByText("Type a question first.").waitFor();
  await page.context().close();
});

test("without an LLM key the UI says so and disables uploads and chat", async () => {
  const page = await newPage("light", NOKEY_URL);
  await open(page);
  const banner = page.locator("#llm-banner");
  await banner.waitFor({ state: "visible" });
  assert.match(await banner.textContent(), /No language model configured/);
  assert.match(await banner.textContent(), /LLM_API_KEY/);
  await register(page);
  assert.equal(await page.locator("#upload-input").isDisabled(), true);
  assert.equal(await page.getByRole("button", { name: "Send" }).isDisabled(), true);
  // no seeded document is created when nothing could index it
  await page.locator("#doc-empty").waitFor({ state: "visible" });
  await page.screenshot({ path: path.join(SHOTS, "missing-key.png") });
  await page.context().close();

  const res = await fetch(`${NOKEY_URL}/api/config`);
  assert.equal((await res.json()).llm, "not_configured");
});

test("dark mode follows the system and the toggle persists", async () => {
  const page = await newPage("dark");
  await open(page);
  const bg = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  assert.equal(await bg(), "rgb(11, 17, 32)");
  const toggle = page.locator("#theme-toggle");
  assert.equal(await toggle.getAttribute("aria-pressed"), "true");
  await toggle.click();
  assert.equal(await bg(), "rgb(245, 247, 251)");
  assert.equal(await toggle.getAttribute("aria-pressed"), "false");
  await page.reload();
  await page.waitForSelector("body[data-ready=true]");
  assert.equal(await bg(), "rgb(245, 247, 251)");
  await toggle.click();
  assert.equal(await bg(), "rgb(11, 17, 32)");

  await register(page);
  await waitReady(page, "Getting started");
  const answer = await ask(page, "Which file types can I upload?");
  await waitAnswered(answer);
  assert.match(await answer.locator(".source-chip").first().textContent(), /Getting started/);
  await page.screenshot({ path: path.join(SHOTS, "chat-dark.png") });
  await page.context().close();
});

test("the stub rejects a wrong key (sanity check of the test double)", async () => {
  const res = await fetch(`${STUB_URL}/models`, { headers: { Authorization: "Bearer wrong" } });
  assert.equal(res.status, 401);
});

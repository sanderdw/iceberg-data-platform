// Browser check of the chat: sign in, start a conversation, answer the interview, approve the plan, and verify the
// generative UI (interview form, profile, plan card, "Based on" citations, the report) under the strict CSP.
//
//   ML_URL=http://localhost:3015 ML_USER=demo-writer ML_PASSWORD=... node scripts/ml-browser.mjs
//
// The extension must run the scripted teacher (LLM_MODEL=test:teacher, ML_ALLOW_TEST_MODEL=1), so the conversation is
// the same every time. ML_MESSAGE names the table ("… from ml_traps.churn_leak in ml-eval"; scripts/trap_tables.py
// writes it); without it the person's first database must hold a table. ML_TARGET names the target.
import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const base = process.env.ML_URL ?? "http://localhost:3015";
const out = process.env.ML_SCREENSHOTS ?? "test-results/ml";
const target = process.env.ML_TARGET ?? "nr_seats";
// The first message; it can name the table as "<namespace>.<table> in <database>". Without it, the suggestion.
const message = process.env.ML_MESSAGE;

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const problems = [];
page.on("console", (m) => {
  if (m.type() === "error") problems.push(m.text());
  if (process.env.ML_DEBUG && m.text().startsWith("ml:")) console.log("  console", m.text());
});
page.on("pageerror", (e) => problems.push(e.message));
const fromApp = (r) => { try { return r.frame().url().startsWith(base); } catch { return false; } };
const external = [];
page.on("request", (r) => {
  if (fromApp(r) && !r.isNavigationRequest() && !/^(data|blob):/.test(r.url()) && !r.url().startsWith(base)) external.push(r.url());
});

function check(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`  ok  ${message}`);
}

try {
  await mkdir(out, { recursive: true });
  await page.goto(base + "/");
  await page.getByRole("button", { name: /Sign in with Keycloak/i }).click();
  await page.fill("#username", process.env.ML_USER ?? "demo-writer");
  await page.fill("#password", process.env.ML_PASSWORD ?? "");
  await page.click("#kc-login");
  await page.getByRole("heading", { name: /Build a model/ }).waitFor({ timeout: 30000 });
  check(true, "signed in to the chat");
  // A rerun starts clean: the plan this check made last time goes first.
  const headers = { "X-Iceberg-Ml": "1" };
  const { plans } = await (await page.request.get(base + "/api/v1/plans")).json();
  for (const plan of plans.filter((p) => p.name === `Predict ${target}`)) {
    await page.request.delete(`${base}/api/v1/plans/${plan.id}?confirmName=${encodeURIComponent(plan.name)}`, { headers });
  }
  if (message) {
    await page.getByRole("textbox", { name: "What would you like to predict?" }).fill(message);
    await page.keyboard.press("Enter");
  } else {
    await page.getByRole("button", { name: "Predict something from a table" }).click();
  }
  const answer = page.getByLabel("Your answer");
  await answer.waitFor({ timeout: 60000 });
  check(await page.getByText("Why it matters:").isVisible(), "the interview asks with its reason");
  await answer.fill(target);
  await page.getByRole("button", { name: "Answer" }).click();
  await page.getByRole("region", { name: "Profile" }).waitFor({ timeout: 120000 });
  check(await page.getByText("Your data as machine learning sees it").isVisible(), "the profile card loads its numbers by id");
  // The Approve button is in the plan panel next to the conversation, never in a message that scrolls away.
  const dock = page.getByRole("region", { name: "Plan and training" });
  const approve = dock.getByRole("button", { name: "Approve and train" });
  await approve.waitFor({ timeout: 60000 });
  await page.getByText("Press Approve and train when you agree").waitFor({ timeout: 60000 });
  const chips = page.locator(".based-on .cite-chip");
  check(await chips.count() > 0, "paragraphs show the findings they cite");
  await chips.first().click();
  check(await page.locator(".cite .finding").first().isVisible(), "a citation opens its evidence");
  await page.screenshot({ path: `${out}/plan.png`, fullPage: true });
  await approve.click();
  await dock.getByText(/Training run · (Queued|Running|Done)/).waitFor({ timeout: 60000 });
  check(await dock.locator(".run-bar, .run-words").first().isVisible(), "the plan panel shows the training run as it goes");
  await page.getByText("A model finds patterns").waitFor({ timeout: 300000 });
  check(await page.getByRole("region", { name: "Why this model" }).isVisible(), "the agent explains the report after training");
  await page.screenshot({ path: `${out}/report-in-chat.png`, fullPage: true });
  await page.getByRole("link", { name: "Open the full report" }).first().click();
  await page.getByRole("heading", { name: "1. Your data as machine learning sees it" }).waitFor({ timeout: 30000 });
  check(await page.getByRole("heading", { name: "2. Why this model" }).isVisible(), "the report has its three chapters");
  await page.screenshot({ path: `${out}/report.png`, fullPage: true });
  check(external.length === 0, `no request leaves the extension (${external.join(", ") || "none"})`);
  check(problems.filter((p) => /Content Security Policy|Refused/.test(p)).length === 0,
    `no CSP violations (${problems.join(" | ") || "none"})`);
  console.log("Machine Learning browser check passed.");
} catch (error) {
  await page.screenshot({ path: `${out}/failed.png`, fullPage: true }).catch(() => undefined);
  console.log(await page.locator("section.chat").innerText().catch(() => ""));
  throw error;
} finally {
  await browser.close();
}

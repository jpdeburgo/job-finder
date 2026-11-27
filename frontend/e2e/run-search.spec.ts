/**
 * The home screen's Run search button, end to end: the browser clicks it, the
 * dashboard asks the search API (backend/api.py) to search, and the search
 * runs for real against the mock job boards (backend/mock_responses.json),
 * saves what it finds in the mock database, and "emails" the digest to the
 * mock outbox. Nothing is faked between the button and the database.
 *
 * The tests run in order against one copy of the mock data: each picks up
 * where the one before left off.
 */

import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { STATE_DIR } from "./servers";

// A job on the mock Supabase board that matches the mock skills.
const NEW_JOB = { id: "supabase-mock-ashby-0001", title: "Software Engineer, Product (TypeScript)" };
// Listed as remote by the mock Insight Global board, but its description says on-site.
const ON_SITE_JOB = "insight-global-900103";
// A search re-scores every saved mock job, so give it time.
const SEARCH_TIMEOUT = 150_000;

interface Summary {
  matches: number;
  fresh: number;
  text: string;
}

test.describe.configure({ mode: "serial" });

test.beforeAll(() => {
  // Start from mock_firestore.json again; both servers copy it back when it's missing.
  fs.rmSync(STATE_DIR, { recursive: true, force: true });
});

/**
 * Open a page (the home screen or the tracker) once it's working: its Run
 * search panel asks for the latest search as soon as the page's scripts are
 * running. Clicking or typing before that would be lost (nothing is wired up yet).
 */
async function open(page: Page, path = "/") {
  const panelReady = page.waitForResponse((response) => response.url().endsWith("/api/runs/latest"));
  await page.goto(path);
  expect((await panelReady).ok()).toBe(true);
}

const runButton = (page: Page) => page.getByRole("button", { name: /^(Run search|Starting…|Searching…)$/ });

async function trackedJobs(page: Page): Promise<number> {
  const line = page.getByText(/\d+ jobs? tracked · reading the mock data/);
  await expect(line).toBeVisible();
  return Number((await line.textContent())?.match(/(\d+) jobs? tracked/)?.[1]);
}

/** Wait until the search that's running finishes, and read its summary. */
async function finishedSearch(page: Page): Promise<Summary> {
  const status = page.getByText(/^Last search finished at /);
  await expect(status).toBeVisible({ timeout: SEARCH_TIMEOUT });
  const text = (await status.textContent()) ?? "";
  const found = text.match(/(\d+) match(?:es)?, (\d+) new\./);
  expect(found, `a summary of what was found: ${text}`).not.toBeNull();
  return { matches: Number(found![1]), fresh: Number(found![2]), text };
}

/** Click Run search and check the panel follows the search while it runs. */
async function startSearch(page: Page) {
  await expect(runButton(page)).toHaveText("Run search");
  await runButton(page).click();
  await expect(runButton(page)).toHaveText("Searching…");
  await expect(runButton(page)).toBeDisabled();
  await expect(page.getByText(/^Searching every site \(started .+\)… This can take several minutes\.$/)).toBeVisible();
}

let first: Summary;

test("Run search finds new jobs, saves them, and emails the digest", async ({ page }) => {
  await open(page);
  await expect(page.getByRole("banner").getByText("Mock mode")).toBeVisible();
  const before = await trackedJobs(page);

  await startSearch(page);
  first = await finishedSearch(page);

  expect(first.fresh).toBeGreaterThan(0);
  expect(first.matches).toBeGreaterThanOrEqual(first.fresh);
  expect(first.text).toContain(`Emailed ${first.fresh} job${first.fresh === 1 ? "" : "s"}.`);
  await expect(runButton(page)).toHaveText("Run search");
  await expect(runButton(page)).toBeEnabled();
  // The page reloads its data when the search finishes.
  await expect(page.getByText(`${before + first.fresh} jobs tracked`)).toBeVisible();

  await page.getByRole("button", { name: "Show output" }).click();
  const output = page.getByLabel("Search output");
  await expect(output).toContainText("Searching Supabase (ashby)");
  await expect(output).toContainText(/Email sent \(mock-[0-9a-f]{16}\)\./);
});

test("the jobs it found are in the tracker, emailed, with the digest they went out in", async ({ page }) => {
  await open(page, "/jobs");
  await page.getByRole("searchbox", { name: "Search" }).fill(NEW_JOB.title);

  await expect(page.getByTestId(`job-row-${NEW_JOB.id}`)).toBeVisible();
  await expect(page.getByLabel(`Status for job ${NEW_JOB.id}`)).toHaveText("Emailed");

  await page.getByRole("button", { name: `Show details for ${NEW_JOB.title}` }).click();
  const digest = page.getByRole("link", { name: "Digest email" });
  await expect(digest).toHaveAttribute("href", /^\/api\/mock\/emails\/mock-[0-9a-f]{16}$/);
  const email = await page.request.get((await digest.getAttribute("href"))!);
  expect(email.status()).toBe(200);
  expect(await email.text()).toContain(NEW_JOB.title);

  // The search's filters ran too: this one's description says it's on-site.
  expect((await page.request.get(`/api/jobs/${ON_SITE_JOB}`)).status()).toBe(404);
});

test("running it again finds the same jobs and has nothing new to email", async ({ page }) => {
  await open(page);
  const before = await trackedJobs(page);

  await startSearch(page);
  const again = await finishedSearch(page);

  expect(again.matches).toBe(first.matches);
  expect(again.fresh).toBe(0);
  expect(again.text).toContain("Nothing new to email.");
  await expect(page.getByText(`${before} jobs tracked`)).toBeVisible();
});

test("clicking Run search in another tab while one is going follows that search", async ({ page, context }) => {
  const other = await context.newPage();
  await open(page);
  await open(other);
  await expect(runButton(other)).toHaveText("Run search");
  const startRequest = (tab: Page) =>
    tab.waitForResponse((response) => response.url().endsWith("/api/runs") && response.request().method() === "POST");

  const started = startRequest(page);
  await startSearch(page);
  const run = (await (await started).json()).run;

  // The other tab still offers to start one; it's told a search is going, and follows that one.
  const joined = startRequest(other);
  await startSearch(other);
  const answer = await joined;
  expect(answer.status()).toBe(409);
  expect((await answer.json()).run.id).toBe(run.id);

  const [here, there] = await Promise.all([finishedSearch(page), finishedSearch(other)]);
  expect(there.text).toBe(here.text);
});

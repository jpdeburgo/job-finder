/**
 * Mock mode: the dashboard on the mock database, for testing offline.
 *
 * Start it with `npm run dev -- --mock` (or `npm run dev:mock`), which sets
 * `IG_MOCK_MODE=1` for the server (scripts/next.mjs). Setting the variable
 * yourself (in the shell, frontend/.env.local, or backend/.env) works too.
 *
 * The search API has to be in mock mode as well
 * (`IG_MOCK_MODE=1 pipenv run uvicorn api:app`); every call to it says which
 * mode the dashboard is in, and it refuses calls from the other mode. See
 * backend/mock_mode.py, which this mirrors:
 *
 * - the database is `backend/mock_state/firestore.json`, a working copy of
 *   `backend/mock_firestore.json` made the first time either side needs it
 *   (delete `backend/mock_state/` to start over);
 * - digest emails land in `backend/mock_state/outbox/` with `mock-...`
 *   message IDs, and a job's "Digest email" link opens them from there.
 */

import fs from "node:fs";
import path from "node:path";
import type { Env } from "./config";
import { isMockMessageId } from "./mock-ids";

export { isMockMessageId, MOCK_MESSAGE_ID_PREFIX } from "./mock-ids";

export const MOCK_ENV_VAR = "IG_MOCK_MODE";
/** Where mock mode keeps what it writes instead of backend/mock_state (STATE_DIR_ENV_VAR in mock_mode.py). */
export const MOCK_STATE_DIR_ENV_VAR = "IG_MOCK_STATE_DIR";
/** Same words as TRUE_WORDS in backend/mock_mode.py. */
const TRUE_WORDS = ["1", "true", "yes", "on"];
/** Sent to the search API with every call (backend/api.py's check_mode). */
export const MODE_HEADER = "X-Job-Finder-Mode";

export const MOCK_SEED_FILENAME = "mock_firestore.json";
export const MOCK_STATE_DIRNAME = "mock_state";
export const MOCK_DB_FILENAME = "firestore.json";
export const MOCK_OUTBOX_DIRNAME = "outbox";

export type Mode = "mock" | "live";

/** Whether `IG_MOCK_MODE` turns mock mode on. */
export function isMockMode(env: Env = process.env): boolean {
  return TRUE_WORDS.includes((env[MOCK_ENV_VAR] ?? "").trim().toLowerCase());
}

export function currentMode(env: Env = process.env): Mode {
  return isMockMode(env) ? "mock" : "live";
}

/** `backend/mock_firestore.json`: the mock data, never changed. */
export function mockSeedPath(backendDirectory: string): string {
  return path.join(backendDirectory, MOCK_SEED_FILENAME);
}

/**
 * `backend/mock_state/`, or `IG_MOCK_STATE_DIR` (relative paths are from the
 * backend directory, like `state_dir` in backend/mock_mode.py).
 */
export function mockStateDir(backendDirectory: string, env: Env = process.env): string {
  const configured = env[MOCK_STATE_DIR_ENV_VAR]?.trim();
  return configured ? path.resolve(backendDirectory, configured) : path.join(backendDirectory, MOCK_STATE_DIRNAME);
}

/** `backend/mock_state/firestore.json`: the working copy mock mode reads and writes. */
export function mockDbPath(backendDirectory: string, env: Env = process.env): string {
  return path.join(mockStateDir(backendDirectory, env), MOCK_DB_FILENAME);
}

/** The saved digest for a mock message ID (`backend/mock_state/outbox/<id>.html`), or null for any other ID. */
export function mockEmailPath(backendDirectory: string, id: string, env: Env = process.env): string | null {
  if (!isMockMessageId(id)) return null;
  return path.join(mockStateDir(backendDirectory, env), MOCK_OUTBOX_DIRNAME, `${id}.html`);
}

/**
 * Copy `seed` to `target` unless `target` exists. Like `seed_copy` in
 * backend/mock_mode.py, the copy appears all at once (a hard link to a
 * finished temporary copy), so the dashboard and the API can both get here
 * first without one reading a half-written file or overwriting the other's
 * changes.
 */
export function seedCopy(seed: string, target: string): void {
  if (fs.existsSync(target)) return;
  if (!fs.existsSync(seed)) {
    throw new Error(`Mock mode needs ${path.basename(seed)} in ${path.dirname(seed)}, and it's missing.`);
  }
  const dir = path.dirname(target);
  fs.mkdirSync(dir, { recursive: true });
  const temporary = path.join(dir, `.seed-${process.pid}-${Date.now()}.tmp`);
  try {
    fs.copyFileSync(seed, temporary);
    try {
      fs.linkSync(temporary, target);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "EEXIST") return; // the search API (or another process) made it first
      // A file system without hard links: fall back to a plain rename.
      if (!fs.existsSync(target)) fs.renameSync(temporary, target);
    }
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

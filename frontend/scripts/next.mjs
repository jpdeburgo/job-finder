#!/usr/bin/env node
/**
 * `next`, plus a --mock flag (Next.js rejects options it doesn't know).
 *
 *   npm run dev -- --mock      the dashboard in mock mode (or: npm run dev:mock)
 *   npm start -- --mock        the same for a production build (or: npm run start:mock)
 *
 * --mock sets IG_MOCK_MODE=1 for the server (see src/lib/mock.ts); every other
 * argument goes to `next` unchanged, so `npm run dev -- --mock --port 3001`
 * works too.
 */

import { spawn } from "node:child_process";
import { createRequire } from "node:module";

const MOCK_FLAG = "--mock";
const MOCK_ENV_VAR = "IG_MOCK_MODE";

const args = process.argv.slice(2);
const mock = args.includes(MOCK_FLAG);
const env = { ...process.env };
if (mock) {
  env[MOCK_ENV_VAR] = "1";
  console.log(
    `Mock mode (${MOCK_ENV_VAR}=1): the dashboard uses backend/mock_state/firestore.json, a copy of ` +
      "backend/mock_firestore.json.\nStart the search API in mock mode too: " +
      `cd backend && ${MOCK_ENV_VAR}=1 pipenv run uvicorn api:app\n`,
  );
}

const next = createRequire(import.meta.url).resolve("next/dist/bin/next");
const child = spawn(process.execPath, [next, ...args.filter((arg) => arg !== MOCK_FLAG)], { stdio: "inherit", env });

// Ctrl+C reaches `next` directly; pass on signals sent to this process alone.
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => child.kill(signal));
}
child.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal ? 1 : 0);
});

/**
 * GET /api/mock/emails/:id, which a job's "Digest email" link opens in mock
 * mode, against a temporary backend directory with a mock outbox.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { GET as getEmail } from "./emails/[id]/route";

const ID = "mock-0123456789abcdef";
const ENV_KEYS = ["IG_MOCK_MODE", "IG_MOCK_STATE_DIR", "IG_BACKEND_DIR"];
const saved: Record<string, string | undefined> = {};
let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "mock-api-"));
  fs.mkdirSync(path.join(dir, "mock_state", "outbox"), { recursive: true });
  fs.writeFileSync(path.join(dir, "mock_state", "outbox", `${ID}.html`), "<p>3 new job match(es)</p>");
  for (const key of ENV_KEYS) {
    saved[key] = process.env[key];
    delete process.env[key];
  }
  process.env.IG_BACKEND_DIR = dir; // no backend/.env to pick up
});

afterEach(() => {
  for (const key of ENV_KEYS) {
    if (saved[key] === undefined) delete process.env[key];
    else process.env[key] = saved[key];
  }
  fs.rmSync(dir, { recursive: true, force: true });
});

const get = (id: string) => getEmail(new Request(`http://localhost/api/mock/emails/${id}`), { params: Promise.resolve({ id }) });

describe("GET /api/mock/emails/:id", () => {
  it("shows a digest from the mock outbox as a page, with nothing in it allowed to run", async () => {
    process.env.IG_MOCK_MODE = "1";
    const response = await get(ID);
    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(response.headers.get("Content-Security-Policy")).toBe("script-src 'none'");
    expect(await response.text()).toBe("<p>3 new job match(es)</p>");
  });

  it("is a 404 outside mock mode", async () => {
    const response = await get(ID);
    expect(response.status).toBe(404);
    expect((await response.json()).error).toBe("Mock emails are only shown in mock mode.");
  });

  it("is a 404 for an email that isn't in the outbox", async () => {
    process.env.IG_MOCK_MODE = "1";
    const response = await get("mock-ffffffffffffffff");
    expect(response.status).toBe(404);
    expect((await response.json()).error).toMatch(/^No mock email mock-ffffffffffffffff in backend\/mock_state\/outbox\//);
  });

  it("only reads mock email IDs, so no other file can be asked for", async () => {
    process.env.IG_MOCK_MODE = "1";
    fs.writeFileSync(path.join(dir, "mock_state", "firestore.json"), "{}");
    for (const id of ["../firestore.json", "..%2Ffirestore.json", "firestore"]) {
      const response = await get(id);
      expect(response.status).toBe(404);
      expect((await response.json()).error).toBe(`${id} isn't a mock email ID.`);
    }
  });
});

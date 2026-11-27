import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { resolveStoreConfig } from "./config";
import { gmailMessageUrl, jobLinks } from "./jobs";
import {
  currentMode,
  isMockMessageId,
  isMockMode,
  mockDbPath,
  mockEmailPath,
  mockSeedPath,
  seedCopy,
} from "./mock";
import { makeJob } from "@/test/factories";

describe("isMockMode", () => {
  it.each(["1", "true", "TRUE", " yes ", "on"])("is on for IG_MOCK_MODE=%j (same words as backend/mock_mode.py)", (value) => {
    expect(isMockMode({ IG_MOCK_MODE: value })).toBe(true);
    expect(currentMode({ IG_MOCK_MODE: value })).toBe("mock");
  });

  it.each(["", "0", "false", "no", "off"])("is off for IG_MOCK_MODE=%j", (value) => {
    expect(isMockMode({ IG_MOCK_MODE: value })).toBe(false);
    expect(currentMode({ IG_MOCK_MODE: value })).toBe("live");
  });

  it("is off when the variable isn't set", () => {
    expect(isMockMode({})).toBe(false);
  });
});

describe("resolveStoreConfig in mock mode", () => {
  it("is always the working copy of backend/mock_firestore.json, whatever else is configured", () => {
    const env = {
      IG_MOCK_MODE: "1",
      IG_STATE_BACKEND: "firestore",
      GOOGLE_APPLICATION_CREDENTIALS: "/keys/firebase.json",
      IG_LOCAL_DB_PATH: "/data/local_firestore.json",
    };
    expect(resolveStoreConfig(env, "/repo/frontend")).toEqual({
      backend: "local",
      path: "/repo/backend/mock_state/firestore.json",
      seedPath: "/repo/backend/mock_firestore.json",
      collections: { jobs: "jobs", runs: "runs", settings: "settings" },
    });
  });

  it("keeps its working data in IG_MOCK_STATE_DIR when that's set (relative to the backend)", () => {
    const env = { IG_MOCK_MODE: "1", IG_MOCK_STATE_DIR: "/tmp/e2e-state" };
    expect(resolveStoreConfig(env, "/repo/frontend")).toMatchObject({
      path: "/tmp/e2e-state/firestore.json",
      seedPath: "/repo/backend/mock_firestore.json",
    });
    expect(mockDbPath("/repo/backend", { IG_MOCK_STATE_DIR: "e2e" })).toBe("/repo/backend/e2e/firestore.json");
    expect(mockEmailPath("/repo/backend", "mock-0123456789abcdef", { IG_MOCK_STATE_DIR: "/tmp/e2e-state" })).toBe(
      "/tmp/e2e-state/outbox/mock-0123456789abcdef.html",
    );
  });

  it("follows IG_BACKEND_DIR", () => {
    const config = resolveStoreConfig({ IG_MOCK_MODE: "true", IG_BACKEND_DIR: "/elsewhere" }, "/repo/frontend");
    expect(config).toMatchObject({ path: mockDbPath("/elsewhere"), seedPath: mockSeedPath("/elsewhere") });
  });

  it("leaves live mode alone", () => {
    expect(resolveStoreConfig({ IG_MOCK_MODE: "0" }, "/repo/frontend")).toEqual({
      backend: "local",
      path: "/repo/backend/local_firestore.json",
      collections: { jobs: "jobs", runs: "runs", settings: "settings" },
    });
  });
});

describe("seedCopy", () => {
  let dir: string;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "mock-"));
  });
  afterEach(() => {
    fs.rmSync(dir, { recursive: true, force: true });
  });

  it("copies the seed when the working copy is missing, and never over it", () => {
    const seed = path.join(dir, "mock_firestore.json");
    const target = path.join(dir, "mock_state", "firestore.json");
    fs.writeFileSync(seed, '{"jobs": {}}');

    seedCopy(seed, target);
    expect(fs.readFileSync(target, "utf-8")).toBe('{"jobs": {}}');

    fs.writeFileSync(target, '{"jobs": {"changed": {}}}');
    seedCopy(seed, target);
    expect(fs.readFileSync(target, "utf-8")).toBe('{"jobs": {"changed": {}}}');
    expect(fs.readdirSync(path.dirname(target))).toEqual(["firestore.json"]); // no temporary files left
  });

  it("says which file is missing", () => {
    expect(() => seedCopy(path.join(dir, "mock_firestore.json"), path.join(dir, "db.json"))).toThrow(
      `Mock mode needs mock_firestore.json in ${dir}, and it's missing.`,
    );
  });
});

describe("mock emails", () => {
  it("recognises the outbox's message IDs and nothing else", () => {
    expect(isMockMessageId("mock-0123456789abcdef")).toBe(true);
    expect(isMockMessageId("18c2f0a1b2c3d4e5")).toBe(false); // Gmail's
    expect(isMockMessageId("mock-../../firestore")).toBe(false);
    expect(isMockMessageId(null)).toBe(false);
  });

  it("finds a mock email in backend/mock_state/outbox/, and refuses any other name", () => {
    expect(mockEmailPath("/repo/backend", "mock-0123456789abcdef", {})).toBe(
      "/repo/backend/mock_state/outbox/mock-0123456789abcdef.html",
    );
    expect(mockEmailPath("/repo/backend", "../firestore")).toBeNull();
    expect(mockEmailPath("/repo/backend", "mock-0123456789abcdef/../../x")).toBeNull();
  });

  it("links a job's digest to the outbox in mock mode and to Gmail otherwise", () => {
    expect(gmailMessageUrl("mock-0123456789abcdef")).toBe("/api/mock/emails/mock-0123456789abcdef");
    expect(gmailMessageUrl("18c2f0a1b2c3d4e5")).toBe("https://mail.google.com/mail/u/0/#all/18c2f0a1b2c3d4e5");
    const job = makeJob({ url: null, title: null, gmail_message_id: "mock-0123456789abcdef" });
    expect(jobLinks(job)).toEqual([{ label: "Digest email", href: "/api/mock/emails/mock-0123456789abcdef" }]);
  });
});

/**
 * Mock outbox message IDs (see lib/mock.ts), kept apart from it because the
 * browser needs them too: a job's "Digest email" link opens a mock email
 * from the outbox instead of Gmail.
 */

/** MOCK_MESSAGE_ID_PREFIX in backend/mock_mode.py: "mock-" and 16 hex digits. */
export const MOCK_MESSAGE_ID_PREFIX = "mock-";
const MOCK_MESSAGE_ID = /^mock-[0-9a-f]{16}$/;

/** Whether `id` is a message ID from the mock outbox (rather than Gmail's). */
export function isMockMessageId(id: string | null | undefined): id is string {
  return typeof id === "string" && MOCK_MESSAGE_ID.test(id);
}

/** Where the dashboard serves a mock email (app/api/mock/emails/[id]). */
export function mockEmailUrl(id: string): string {
  return `/api/mock/emails/${encodeURIComponent(id)}`;
}

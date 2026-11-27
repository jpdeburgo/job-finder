/**
 * Where the end-to-end tests run the app: both halves in mock mode, on ports
 * of their own, with mock data in a throwaway directory. Your own mock data
 * (backend/mock_state/) and any dev server you have running are left alone.
 */

import os from "node:os";
import path from "node:path";

export const API_PORT = 8765;
export const WEB_PORT = 3100;
export const API_URL = `http://127.0.0.1:${API_PORT}`;
// localhost, not 127.0.0.1: `next dev` only serves its scripts to localhost
// unless told otherwise (allowedDevOrigins), and the page would never come alive.
export const WEB_URL = `http://localhost:${WEB_PORT}`;

/**
 * IG_MOCK_STATE_DIR for both servers: the mock database (a copy of
 * backend/mock_firestore.json, made again whenever it's deleted) and the
 * outbox. Deleting it starts the tests from fresh mock data.
 */
export const STATE_DIR = path.join(os.tmpdir(), "job-finder-e2e");

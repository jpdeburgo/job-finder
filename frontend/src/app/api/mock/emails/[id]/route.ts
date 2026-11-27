import fs from "node:fs/promises";
import { jsonResponse } from "@/lib/api";
import { backendDir, loadBackendEnv } from "@/lib/config";
import { isMockMode, mockEmailPath } from "@/lib/mock";

type Context = { params: Promise<{ id: string }> };

/**
 * GET /api/mock/emails/:id — a digest email mock mode "sent" (saved in
 * backend/mock_state/outbox/<id>.html), as a page. What a job's "Digest
 * email" link opens in mock mode instead of Gmail. 404 outside mock mode.
 */
export async function GET(_request: Request, context: Context) {
  const { id } = await context.params;
  const backend = backendDir();
  loadBackendEnv(backend);
  if (!isMockMode()) return jsonResponse({ error: "Mock emails are only shown in mock mode." }, 404);
  const file = mockEmailPath(backend, id);
  if (!file) return jsonResponse({ error: `${id} isn't a mock email ID.` }, 404);
  let html: string;
  try {
    html = await fs.readFile(file, "utf-8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return jsonResponse(
      { error: `No mock email ${id} in backend/mock_state/outbox/ (it goes when mock_state/ is deleted).` },
      404,
    );
  }
  return new Response(html, {
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      // The digest is plain HTML; nothing in it should run.
      "Content-Security-Policy": "script-src 'none'",
    },
  });
}

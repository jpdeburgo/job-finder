import { TestTubeDiagonalIcon } from "lucide-react";
import { connection } from "next/server";
import { Badge } from "@/components/ui/badge";
import { backendDir, loadBackendEnv } from "@/lib/config";
import { isMockMode } from "@/lib/mock";

/**
 * "Mock mode" in the header on every page while the dashboard runs in mock
 * mode (`npm run dev -- --mock`; see lib/mock.ts). Read at request time, so a
 * build never bakes in the mode it was built in.
 */
export async function MockModeBadge() {
  await connection();
  // IG_MOCK_MODE may come from the script's .env, like the store settings.
  loadBackendEnv(backendDir());
  return isMockMode() ? <MockBadge /> : null;
}

export function MockBadge() {
  return (
    <Badge
      variant="outline"
      className="border-sky-300 text-sky-700 dark:border-sky-800 dark:text-sky-300"
      title="Testing offline: mock job boards, mock database, emails saved to backend/mock_state/outbox/, simulated AI"
    >
      <TestTubeDiagonalIcon aria-hidden />
      Mock mode
    </Badge>
  );
}

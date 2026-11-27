import { CloudIcon, FlaskConicalIcon, HardDriveIcon, TestTubeDiagonalIcon } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import type { StoreInfo } from "@/lib/types";

/** One-line banner saying which database the dashboard is reading. */
export function StoreBanner({ store }: { store: StoreInfo }) {
  const kind = store.mock ? "mock" : store.emulator ? "emulator" : store.backend;
  const label = { mock: "Mock mode", emulator: "Emulator", firestore: "Firestore", local: "Local file" }[kind];
  const Icon = { mock: TestTubeDiagonalIcon, emulator: FlaskConicalIcon, firestore: CloudIcon, local: HardDriveIcon }[kind];
  const tone = {
    mock: "border-sky-300 dark:border-sky-800",
    emulator: "border-violet-300 dark:border-violet-800",
    firestore: "border-green-300 dark:border-green-800",
    local: "border-amber-300 dark:border-amber-800",
  }[kind];

  return (
    <Alert role="status" className={tone}>
      <Icon />
      <AlertTitle className="flex items-center gap-2">
        <Badge variant="secondary">{label}</Badge>
        <code className="text-xs break-all">{store.description}</code>
      </AlertTitle>
      {kind === "mock" && (
        <AlertDescription>
          <p>
            Testing offline: the job boards answer with mock data, digest emails are saved in{" "}
            <code>backend/mock_state/outbox/</code> instead of sent, and reading a resume with AI is simulated. Changes
            are saved to this copy of <code>backend/mock_firestore.json</code>; delete <code>backend/mock_state/</code>{" "}
            to start over.
          </p>
        </AlertDescription>
      )}
      {kind === "local" && (
        <AlertDescription>
          <p>
            No Firebase settings found in <code>frontend/.env.local</code>
            {store.envFile ? (
              <>
                {" "}
                or <code>{store.envFile}</code>
              </>
            ) : (
              <>
                , and no <code>.env</code> exists in <code>backend/</code> or a parent directory
              </>
            )}
            . Set <code>GOOGLE_APPLICATION_CREDENTIALS</code> (or <code>IG_STATE_BACKEND=firestore</code>) in one of
            them to use the real database.
          </p>
        </AlertDescription>
      )}
    </Alert>
  );
}

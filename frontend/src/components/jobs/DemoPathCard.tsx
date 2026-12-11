import { Play } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import type { DemoStart } from "../../api/types";
import { useProject } from "../../context/ProjectContext";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";

/** The 3-click demo: pick the demo project, run the headline job, read the report with its sources.
 *  The job may stop once to ask one question; "Continue" on the job page finishes it. */
export function DemoPathCard() {
  const { project, setProjectId } = useProject();
  const navigate = useNavigate();
  const [start, setStart] = useState<DemoStart | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { api.demoStart().then(setStart).catch(() => setStart(null)); }, []);
  if (!start?.enabled) return null;

  const chosen = start.projects.find((p) => p.id === project?.id)?.id ?? start.projects[0].id;
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setProjectId(chosen);
      const job = await api.createJob({ instruction: start.headline.instruction, project_id: chosen });
      navigate(`/jobs/${job.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the job");
      setBusy(false);
    }
  };

  return (
    <Card className="border-accent/40 p-5">
      <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div className="min-w-0">
          <p className="text-sm font-semibold">Try Amber in 3 clicks</p>
          <p className="mt-1 text-xs text-muted"
             title="1. Run the job. 2. If Amber asks a question, press Continue. 3. Read the report and click any source chip.">
            {start.headline.title}
          </p>
          {error && <p className="mt-1 text-xs text-err">{error}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {start.projects.length > 1 && (
            <select value={chosen} onChange={(e) => setProjectId(e.target.value)} aria-label="Demo project"
                    className="rounded-lg border border-line bg-card px-3 py-2 text-sm">
              {start.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          )}
          <Button onClick={run} disabled={busy}><Play size={14} /> {busy ? "Starting…" : "Run the demo job"}</Button>
        </div>
      </div>
    </Card>
  );
}

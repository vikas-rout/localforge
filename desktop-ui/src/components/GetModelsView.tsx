import { ChevronDown, Download, ExternalLink, RefreshCw, Search, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { UseModel } from "../App";
import { api, diskSize, errorText, on, samePath, type DownloadStep, type Fit, type HubFile, type HubRepo, type LocalModel, type ModelSettings, type Overview } from "../lib/api";

const FITS: Record<Fit, { text: string; hint: string; look: string }> = {
  good: { text: "Fits", hint: "Fits in fast memory, so it runs at full speed.", look: "tag-good" },
  slow: { text: "Slow here", hint: "Too big for fast memory. It may run, but slowly.", look: "tag-warn" },
  "too-big": { text: "Too big", hint: "This computer does not have enough memory for it.", look: "tag-bad" },
  unsupported: { text: "Will not run", hint: "It needs other hardware or a newer engine.", look: "tag-bad" },
};

export function FitTag({ fit }: { fit: Fit }) {
  const { text, hint, look } = FITS[fit];
  return (
    <span className={`tag ${look}`} title={hint}>
      {text}
    </span>
  );
}

interface Job {
  state: "running" | "stopped" | "failed";
  step: DownloadStep | null;
  problem?: string;
  /** Speed in bytes a second, measured since this start. */
  speed: number;
  since: { at: number; done: number } | null;
}

const STEP_TEXT: Record<DownloadStep["state"], string> = {
  checking: "Checking",
  downloading: "Downloading",
  reconnecting: "Connection lost, trying again",
  done: "Finishing",
  saved: "Finishing",
};

function timeLeft(job: Job): string {
  const { done = 0, total = 0 } = job.step ?? {};
  if (job.step?.state !== "downloading" || job.speed < 1000) return "";
  const minutes = (total - done) / job.speed / 60;
  return minutes < 1 ? "less than a minute left" : minutes < 90 ? `about ${Math.round(minutes)} min left` : `about ${(minutes / 60).toFixed(1)} hours left`;
}

interface RowProps {
  file: HubFile;
  title: string;
  job: Job | undefined;
  installed: LocalModel | undefined;
  onStart: () => void;
  onUse: UseModel;
  active: (path: string) => string | null;
}

function UseButtons({ path, settings, onUse, role, fresh = false }: { fresh?: boolean; path: string; settings: ModelSettings | null; onUse: UseModel; role: string | null }) {
  const [busy, setBusy] = useState(false);
  const use = async (roles: Parameters<UseModel>[2]) => {
    setBusy(true);
    await onUse(path, settings, roles);
    setBusy(false);
  };
  if (role === "both") return <span className="tag tag-good">In use</span>;
  return (
    <>
      {role && <span className="tag tag-good">{role === "builder" ? "In use as builder" : "In use as planner"}</span>}
      <button type="button" className={`btn ${fresh ? "btn-primary" : ""}`} disabled={busy} title="One model plans and writes the code. It stays loaded, so switching is instant." onClick={() => void use(["planner", "builder"])}>
        {busy ? "Saving…" : "Use for everything"}
      </button>
      {role !== "builder" && (
        <button type="button" className="btn" disabled={busy} title="Only the builder uses it. The planner stays as it is." onClick={() => void use(["builder"])}>
          Builder only
        </button>
      )}
    </>
  );
}

function ModelRow({ file, title, job, installed, onStart, onUse, active }: RowProps) {
  const running = job?.state === "running";
  const { done = 0, total = file.size } = job?.step ?? {};
  const share = total ? Math.min(100, (done / total) * 100) : 0;
  return (
    <li className="border-t border-line px-4 py-3.5 first:border-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        <div className="min-w-0 flex-1 basis-72">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            <span className="break-words">{title}</span>
            <FitTag fit={file.fit} />
          </p>
          {file.about && <p className="mt-1 text-soft">{file.about}</p>}
          <p className="mt-1 font-mono text-xs break-all text-soft">{file.file.split("/").at(-1)}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {installed ? (
            <UseButtons path={installed.path} settings={installed.settings} onUse={onUse} role={active(installed.path)} fresh={job !== undefined} />
          ) : running ? (
            <button type="button" className="btn" onClick={() => void api.cancelDownload(file.file)}>
              <X />
              Stop
            </button>
          ) : (
            <button type="button" className="btn" disabled={file.fit === "unsupported" || file.fit === "too-big"} title={FITS[file.fit].hint} onClick={onStart}>
              <Download />
              {job ? "Resume" : "Download"} {diskSize(file.size)}
            </button>
          )}
        </div>
      </div>
      {running && (
        <div className="mt-3">
          <div role="progressbar" aria-label={`Downloading ${title}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share)} className="h-2 overflow-hidden rounded-full bg-zinc-800">
            <div className="h-full rounded-full bg-emerald-400 transition-[width] duration-500" style={{ width: `${share}%` }} />
          </div>
          <p className="mt-1.5 flex flex-wrap justify-between gap-x-4 text-xs text-soft tabular-nums">
            <span>
              {job.step ? STEP_TEXT[job.step.state] : "Starting"} {Math.floor(share)}%
            </span>
            <span>
              {diskSize(done)} of {diskSize(total)}
            </span>
            {timeLeft(job) && <span>{timeLeft(job)}</span>}
          </p>
        </div>
      )}
      {job?.state === "stopped" && !installed && <p className="mt-2 text-xs text-soft">Stopped. What is already downloaded is kept.</p>}
      {job?.state === "failed" && !installed && (
        <p role="alert" className="mt-2 text-xs break-words text-rose-300">
          {job.problem}
        </p>
      )}
    </li>
  );
}

function RepoRow({ repo, row }: { repo: HubRepo; row: (file: HubFile) => ReactNode }) {
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState<HubFile[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const load = () => {
    setProblem(null);
    api.modelFiles(repo.repo).then(setFiles, (error: unknown) => setProblem(errorText(error)));
  };
  const toggle = () => {
    if (!open && !files) load();
    setOpen(!open);
  };
  return (
    <li className="border-t border-line first:border-0">
      <button type="button" aria-expanded={open} onClick={toggle} className="flex w-full cursor-pointer items-center gap-3 px-4 py-3.5 text-left transition-colors hover:bg-raised">
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">{repo.repo.split("/")[1]}</span>
          <span className="mt-0.5 block text-xs text-soft">by {repo.repo.split("/")[0]}</span>
        </span>
        <span className="text-xs whitespace-nowrap text-soft tabular-nums">{repo.downloads.toLocaleString("en-US")} downloads</span>
        <ChevronDown className={`size-4 shrink-0 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden />
      </button>
      {open && (
        <div className="border-t border-line bg-canvas/50">
          {problem ? (
            <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <p role="alert" className="min-w-0 flex-1 text-rose-300">
                {problem}
              </p>
              <button type="button" className="btn" onClick={load}>
                <RefreshCw />
                Try again
              </button>
            </div>
          ) : !files ? (
            <p className="px-4 py-3 text-soft">Reading the list of sizes…</p>
          ) : !files.length ? (
            <p className="px-4 py-3 text-soft">There is no model file here that LocalForge can use.</p>
          ) : (
            <>
              <p className="px-4 pt-3 text-xs text-soft">Each row is the same model in another size. Bigger is more exact. Choose the biggest one marked “Fits”.</p>
              <ul>{files.map(row)}</ul>
            </>
          )}
        </div>
      )}
    </li>
  );
}

interface Props {
  overview: Overview | null;
  refresh: () => Promise<unknown>;
  builderPath: string;
  plannerPath: string;
  onUse: UseModel;
  onProgress: (percent: number | null) => void;
}

export default function GetModelsView({ overview, refresh, builderPath, plannerPath, onUse, onProgress }: Props) {
  const searchId = useId();
  const [jobs, setJobs] = useState<Record<string, Job>>({});
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<HubRepo[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const latest = useRef(0);

  useEffect(
    () =>
      on("download", ({ file, step }) =>
        setJobs((before) => {
          const job = before[file];
          if (!job || job.state !== "running" || step.done === undefined) return before;
          const now = Date.now();
          const since = step.state === "downloading" ? (job.since ?? { at: now, done: step.done }) : null;
          const seconds = since ? (now - since.at) / 1000 : 0;
          const speed = since && seconds > 3 ? (step.done - since.done) / seconds : 0;
          return { ...before, [file]: { ...job, step, since, speed } };
        }),
      ),
    [],
  );

  useEffect(() => {
    const running = Object.values(jobs).filter((job) => job.state === "running");
    const sum = (key: "done" | "total") => running.reduce((all, job) => all + (job.step?.[key] ?? 0), 0);
    onProgress(running.length ? Math.floor((100 * sum("done")) / Math.max(sum("total"), 1)) : null);
  }, [jobs, onProgress]);

  const start = useCallback(
    async (file: HubFile) => {
      const set = (job: Partial<Job>) => setJobs((before) => ({ ...before, [file.file]: { ...(before[file.file] ?? { step: null }), state: "running", speed: 0, since: null, ...job } as Job }));
      set({ problem: undefined });
      try {
        const path = await api.downloadModel(file.repo, file.file);
        if (path) await refresh();
        set({ state: "stopped" });
      } catch (error) {
        set({ state: "failed", problem: errorText(error) });
      }
    },
    [refresh],
  );

  const search = async (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) return;
    const ticket = ++latest.current;
    setSearching(true);
    setProblem(null);
    try {
      const found = await api.searchModels(query);
      if (ticket === latest.current) setResults(found);
    } catch (error) {
      if (ticket === latest.current) {
        setResults(null);
        setProblem(errorText(error));
      }
    } finally {
      if (ticket === latest.current) setSearching(false);
    }
  };
  const clear = () => {
    latest.current++;
    setQuery("");
    setResults(null);
    setProblem(null);
    setSearching(false);
  };

  const active = (path: string) => {
    const [builder, planner] = [samePath(path, builderPath), samePath(path, plannerPath)];
    return builder && planner ? "both" : builder ? "builder" : planner ? "planner" : null;
  };
  const row = (title: (file: HubFile) => string) =>
    function Row(file: HubFile) {
      const base = file.file.split("/").at(-1);
      return (
        <ModelRow
          key={`${file.repo}/${file.file}`}
          file={file}
          title={title(file)}
          job={jobs[file.file]}
          installed={overview?.installed.find((model) => model.file === base && model.size === file.size)}
          onStart={() => void start(file)}
          onUse={onUse}
          active={active}
        />
      );
    };
  const others = overview?.installed.filter((model) => !overview.recommended.some((file) => file.file === model.file)) ?? [];

  return (
    <div className="overflow-y-auto">
    <div className="page">
      <header>
        <h1 className="text-base font-semibold">Get models</h1>
        <p className="mt-1 text-soft">A model is the AI that does the work. Download one, then press “Use for everything”.</p>
        {overview && (
          <p className="mt-1 text-xs break-all text-soft">
            Saved in {overview.folder}. {diskSize(overview.free_disk)} free.
          </p>
        )}
      </header>

      <form role="search" className="flex gap-2" onSubmit={(event) => void search(event)}>
        <label htmlFor={searchId} className="sr-only">
          Search Hugging Face
        </label>
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute top-2.5 left-3 size-4 text-zinc-500" aria-hidden />
          <input id={searchId} className="field pl-9" placeholder="Search Hugging Face, or paste a link" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        {(results || problem) && (
          <button type="button" className="btn" onClick={clear}>
            <X />
            Clear
          </button>
        )}
        <button type="submit" className="btn" disabled={!query.trim() || searching}>
          {searching ? "Searching…" : "Search"}
        </button>
      </form>

      {problem && (
        <p role="alert" className="text-rose-300">
          {problem}
        </p>
      )}
      {results && (
        <section>
          <h2 className="heading mb-3">Results from Hugging Face</h2>
          {results.length ? (
            <ul className="card overflow-hidden">
              {results.map((repo) => (
                <RepoRow key={repo.repo} repo={repo} row={row((file) => `${file.name} ${file.file.match(/(UD-)?(I?Q\d\w*|NVFP4|BF16|F16|STQ-[\d.]+bpw)/i)?.[0] ?? ""}`.trim())} />
              ))}
            </ul>
          ) : (
            <p className="text-soft">Nothing found. Try a shorter name, such as “qwen” or “devstral”.</p>
          )}
        </section>
      )}

      <section>
        <h2 className="heading mb-3">Best for this computer</h2>
        {overview ? (
          <ul className="card">{overview.recommended.map(row((file) => file.name))}</ul>
        ) : (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-soft">Checking your computer…</p>
            <button type="button" className="btn" onClick={() => void refresh()}>
              <RefreshCw />
              Check again
            </button>
          </div>
        )}
      </section>

      {others.length > 0 && (
        <section>
          <h2 className="heading mb-3">Also on this computer</h2>
          <ul className="card">
            {others.map((model) => (
              <li key={model.path} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 border-t border-line px-4 py-3.5 first:border-0">
                <div className="min-w-0 flex-1 basis-72">
                  <p className="flex flex-wrap items-center gap-2 font-medium">
                    {model.name}
                    <FitTag fit={model.fit} />
                  </p>
                  <p className="mt-1 font-mono text-xs break-all text-soft">
                    {model.file} ({diskSize(model.size)})
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <UseButtons path={model.path} settings={model.settings} onUse={onUse} role={active(model.path)} />
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p className="flex items-center gap-1.5 text-xs text-soft">
        <ExternalLink className="size-3.5 shrink-0" aria-hidden />
        Models come from huggingface.co. Each has its own licence, shown on its page there.
      </p>
    </div>
    </div>
  );
}

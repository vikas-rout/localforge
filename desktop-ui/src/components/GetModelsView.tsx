import { ChevronDown, Download, RefreshCw, Search, X } from "lucide-react";
import { useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { UseModel } from "../App";
import { api, diskSize, errorText, type HubFile, type HubRepo, type LocalModel, type Overview } from "../lib/api";
import type { Downloads } from "../lib/downloads";
import { FITS, FitTag } from "./FitTag";
import { Page, Progress, Row, Section, StopButton } from "./ui";

const baseName = (file: string) => file.split("/").at(-1) ?? file;
const quantOf = (file: string) => file.match(/(UD-)?(I?Q\d\w*|NVFP4|BF16|F16|STQ-[\d.]+bpw)/i)?.[0] ?? "";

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
    <div className="border-t border-line first:border-0">
      <button type="button" aria-expanded={open} onClick={toggle} className="flex w-full cursor-pointer items-center gap-4 px-4 py-3.5 text-left transition-colors hover:bg-raised">
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">{repo.repo.split("/")[1]}</span>
          <span className="hint mt-0.5 block">
            by {repo.repo.split("/")[0]}, {repo.downloads.toLocaleString("en-US")} downloads
          </span>
        </span>
        <span className="hint whitespace-nowrap">{open ? "Hide sizes" : "Show sizes"}</span>
        <ChevronDown className={`size-4 shrink-0 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden />
      </button>
      {open && (
        <div className="border-t border-line bg-canvas/50">
          {problem ? (
            <Row title={<span className="text-rose-300">{problem}</span>}>
              <button type="button" className="btn" onClick={load}>
                <RefreshCw />
                Try again
              </button>
            </Row>
          ) : !files ? (
            <p className="px-4 py-3 text-soft">Reading the list of sizes…</p>
          ) : !files.length ? (
            <p className="px-4 py-3 text-soft">There is no model file here that LocalForge can use.</p>
          ) : (
            <>
              <p className="hint border-b border-line px-4 py-3">Each row is the same model in another size. Bigger is more exact. Choose the biggest one marked “Fits”.</p>
              {files.map(row)}
            </>
          )}
        </div>
      )}
    </div>
  );
}

interface Props {
  overview: Overview | null;
  downloads: Downloads;
  refresh: () => Promise<unknown>;
  /** False until the first model is chosen. Then a finished download is used at once. */
  hasModel: boolean;
  onUse: UseModel;
  onShowModels: () => void;
}

export default function GetModelsView({ overview, downloads, refresh, hasModel, onUse, onShowModels }: Props) {
  const searchId = useId();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<HubRepo[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [ready, setReady] = useState<HubFile | null>(null);
  const latest = useRef(0);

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

  const local = (file: HubFile): LocalModel | undefined => overview?.installed.find((model) => model.file === baseName(file.file) && model.size === file.size);
  const start = async (file: HubFile) => {
    let path = "";
    const finished = await downloads.start(file.file, async () => (path = (await api.downloadModel(file.repo, file.file)) ?? ""));
    if (!finished) return;
    if (!hasModel) await onUse(path, file.settings ?? null);
    else {
      await refresh();
      setReady(file);
    }
  };
  const row = (title: (file: HubFile) => string) =>
    function FileRow(file: HubFile) {
      const job = downloads.jobs[file.file];
      const running = job?.state === "running";
      return (
        <Row
          key={`${file.repo}/${file.file}`}
          title={
            <>
              {title(file)}
              <FitTag fit={file.fit} />
            </>
          }
          hint={file.about ?? baseName(file.file)}
          below={job && <Progress job={job} label={`Downloading ${title(file)}`} />}
        >
          {local(file) ? (
            <span className="tag-slot">
              <span className="tag tag-good">Downloaded</span>
            </span>
          ) : running ? (
            <StopButton onClick={() => downloads.stop(file.file)} />
          ) : (
            <button type="button" className="btn" disabled={file.fit === "unsupported" || file.fit === "too-big"} title={FITS[file.fit].hint} onClick={() => void start(file)}>
              <Download />
              {job ? "Resume" : "Get"} {diskSize(file.size)}
            </button>
          )}
        </Row>
      );
    };
  const readyModel = ready && local(ready);

  return (
    <Page title="Get models" text="Download another AI model. The ones you already have are under My models.">
      {readyModel && (
        <section className="card overflow-hidden">
          <Row title={`${readyModel.name} is downloaded`} hint="Use it now, or choose it later under My models.">
            <button type="button" className="btn" onClick={() => setReady(null)}>
              Later
            </button>
            <button type="button" className="btn btn-primary" onClick={() => void onUse(readyModel.path, readyModel.settings).then(() => setReady(null))}>
              Use it now
            </button>
          </Row>
        </section>
      )}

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
        <button type="submit" className="btn min-w-24" disabled={!query.trim() || searching}>
          {searching ? "Searching…" : "Search"}
        </button>
      </form>

      {problem && (
        <p role="alert" className="text-rose-300">
          {problem}
        </p>
      )}
      {results && (
        <Section title="Search results">
          {results.length ? (
            results.map((repo) => <RepoRow key={repo.repo} repo={repo} row={row((file) => `${file.name} ${quantOf(file.file)}`.trim())} />)
          ) : (
            <p className="px-4 py-3.5 text-soft">Nothing found. Try a shorter name, such as “qwen” or “devstral”.</p>
          )}
        </Section>
      )}

      <Section title="Suggested for this computer" hint="Best first. Models you already have are left out.">
        {!overview ? (
          <p className="px-4 py-3.5 text-soft">Checking your computer…</p>
        ) : overview.recommended.length ? (
          overview.recommended.map(row((file) => file.name))
        ) : (
          <Row title="You have all suggested models" hint="Search above to find others.">
            <button type="button" className="btn" onClick={onShowModels}>
              My models
            </button>
          </Row>
        )}
      </Section>
      <p className="hint">Models come from huggingface.co. Each has its own licence, shown on its page there.</p>
    </Page>
  );
}

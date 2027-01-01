import { Check, ChevronDown, Copy, Download, ExternalLink, Gauge, Link, MemoryStick, Play, RotateCw, SlidersHorizontal, Square, Stethoscope, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import type { Attempt } from "../App";
import { api, copyText, errorText, gigabytes, modelName, ROLES, samePath, type AppInfo, type BenchResult, type ConfigView, type DoctorReport, type Overview, type Role, type Telemetry } from "../lib/api";
import type { Tab } from "./Sidebar";
import StatusBadge from "./StatusBadge";

const ROLE_TEXT: Record<Role, { title: string; job: string }> = {
  planner: { title: "Planner", job: "Reads your code and writes the plan" },
  builder: { title: "Builder", job: "Writes and tests the code" },
};

interface ModelCardProps {
  /** Both roles when they use the same file. */
  roles: Role[];
  model: string;
  path: string;
  missing: boolean;
  telemetry: Telemetry | null;
  busy: Role | null;
  setBusy: (role: Role | null) => void;
  onOpen: (tab: Tab) => void;
}

const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);
const engineName = (engine: string) => (engine === "basalt" ? "Basalt" : engine);

function Meter({ label, used, total }: { label: string; used: number; total: number }) {
  const share = total > 0 ? Math.min(100, (used / total) * 100) : 0;
  const color = share >= 95 ? "bg-rose-400" : share >= 85 ? "bg-amber-400" : "bg-emerald-400";
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(share)}
      className="mt-3 h-2 overflow-hidden rounded-full bg-zinc-800"
    >
      <div className={`h-full rounded-full transition-[width] duration-500 ${color}`} style={{ width: `${share}%` }} />
    </div>
  );
}

/** One model with its job, its state and a speed test. */
function ModelCard({ roles, model, path, missing, telemetry, busy, setBusy, onOpen }: ModelCardProps) {
  const [result, setResult] = useState<BenchResult | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [seconds, setSeconds] = useState(0);
  const role = roles[0] ?? "builder";
  const testing = busy === role;
  const running = telemetry?.state === "running";
  const loaded = running && telemetry.activeRole !== null && (roles as string[]).includes(telemetry.activeRole);

  useEffect(() => {
    if (!testing) return;
    const started = Date.now();
    setSeconds(0);
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 250);
    return () => clearInterval(timer);
  }, [testing]);
  // A result belongs to the model it was measured with.
  useEffect(() => {
    setResult(null);
    setProblem(null);
  }, [path]);

  const run = async () => {
    setBusy(role);
    setProblem(null);
    setResult(null);
    try {
      setResult(await api.runBench(role));
    } catch (error) {
      setProblem(errorText(error));
    } finally {
      setBusy(null);
    }
  };

  const both = roles.length > 1;
  const status = missing
    ? "The model file is missing. Choose another one."
    : loaded
      ? telemetry.inflight
        ? "Answering now"
        : "Loaded and ready"
      : running
        ? "Loads with your first message"
        : "Starts when LocalForge is on";
  return (
    <section className="card flex min-w-0 flex-col p-4">
      <h3 className="heading">{both ? "Planner and builder" : ROLE_TEXT[role].title}</h3>
      <p className="mt-0.5 text-xs text-soft">{both ? "One model plans, writes and tests the code" : ROLE_TEXT[role].job}</p>
      <p className="mt-3 text-base font-semibold break-words" title={path}>
        {model}
      </p>
      <p className={`mt-1 flex items-center gap-2 text-xs ${missing ? "text-amber-300" : "text-soft"}`}>
        <span className={`size-2 shrink-0 rounded-full ${missing ? "bg-amber-400" : loaded ? "bg-emerald-400" : "bg-zinc-500"}`} aria-hidden />
        {status}
      </p>
      {loaded && (
        <p className="mt-1 text-xs text-soft">
          Remembers up to {(telemetry.maxContext ?? 0).toLocaleString("en-US")} tokens. Runs on {engineName(telemetry.engine ?? "")}
          {telemetry.tier ? `, ${telemetry.tier} mode` : ""}.
        </p>
      )}
      <p className={`mt-3 text-xs break-words ${problem ? "text-rose-300" : "text-soft"}`} aria-live="polite">
        {testing
          ? `Testing for ${seconds} s. Loading the model can take a few minutes.`
          : (problem ??
            (result ? (
              <>
                <strong className="font-semibold text-ink tabular-nums">{result.tokensPerSec.toFixed(1)} tokens a second</strong>, first word after{" "}
                <span className="tabular-nums">{result.firstTokenSec.toFixed(1)} s</span>
                {` (measured over ${result.tokens} tokens)`}
              </>
            ) : null))}
      </p>
      <div className="mt-auto flex flex-wrap gap-2 pt-3">
        <button type="button" className={`btn ${missing ? "btn-primary" : ""}`} onClick={() => onOpen("models")}>
          <SlidersHorizontal />
          {missing ? "Choose a model" : "Change"}
        </button>
        {testing ? (
          <button type="button" className="btn" onClick={() => void api.cancelBench()}>
            <X />
            Cancel
          </button>
        ) : (
          <button type="button" className="btn" disabled={!running || missing || busy !== null} title={running ? undefined : "Start LocalForge first"} onClick={() => void run()}>
            <Gauge />
            Test speed
          </button>
        )}
      </div>
    </section>
  );
}

function Memory({ title, used, total, note, children }: { title: string; used: number; total: number; note: string; children?: ReactNode }) {
  return (
    <section className="card flex min-w-0 flex-col p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <h3 className="heading">{title}</h3>
        <p className="text-xs text-soft tabular-nums">{total ? `${gigabytes(used)} of ${gigabytes(total)} in use` : "Unknown"}</p>
      </div>
      <Meter label={`${title} in use`} used={used} total={total} />
      <p className="mt-2 text-xs text-soft">{note}</p>
      {children && <div className="mt-auto pt-3">{children}</div>}
    </section>
  );
}

function Step({ number, done, title, children }: { number: number; done: boolean; title: string; children: ReactNode }) {
  return (
    <li className="flex items-start gap-3 border-t border-line px-4 py-2.5">
      <span
        className={`mt-1.5 flex size-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${done ? "bg-emerald-400 text-zinc-950" : "border border-line bg-raised text-ink"}`}
      >
        {done ? <Check className="size-3.5" role="img" aria-label="Done" /> : number}
      </span>
      <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="flex min-h-9 items-center font-medium">{title}</p>
        {children}
      </div>
    </li>
  );
}

function doctorRows(report: DoctorReport, url: string): [string, string, boolean][] {
  const hw = report.hardware;
  const memory = hw.total_mib
    ? `${gigabytes(hw.total_mib)} total, ${gigabytes(hw.free_mib)} free`
    : hw.gpu_available
      ? "Unknown. Set hardware.vram_total_mib in localforge.yaml"
      : `No GPU memory, ${gigabytes(hw.ram_mib)} RAM`;
  return [
    ["LocalForge", report.version, true],
    ["Device", hw.name, true],
    ["Memory", memory, hw.total_mib > 0 || !hw.gpu_available],
    ["Blackwell Turbo", hw.is_blackwell ? "Supported" : "Not supported (optional)", true],
    ["Best preset", report.recommended_preset, true],
    ["Config file", report.config ?? "None. Using the defaults", report.config !== null],
    ["llama-server", report.llama_server ?? "Not found", report.llama_server !== null],
    ["Basalt", report.basalt ?? "Not found (optional)", true],
    ["ComfyUI", report.comfyui ? "Running" : "Not running (optional)", true],
    ["Server", report.router ? "Running" : "Not running", report.router],
    ["Address for other apps", `${url}/v1`, true],
    ...Object.entries(report.models).map(([role, model]): [string, string, boolean] => [
      `${capital(role)} model`,
      !model.path
        ? "Not set"
        : model.exists
          ? `Found. Context up to ${model.max_context.toLocaleString("en-US")} (${model.tier} tier)`
          : `File not found: ${model.path}`,
      model.exists,
    ]),
  ];
}

function Doctor({ url, onClose }: { url: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let current = true;
    dialog.current?.showModal();
    api.runDoctor().then(
      (value) => current && setReport(value),
      (error: unknown) => current && setProblem(errorText(error)),
    );
    return () => {
      current = false;
    };
  }, []);

  const rows = report ? doctorRows(report, url) : [];
  const copy = () =>
    copyText(rows.map(([name, value]) => `${name}: ${value}`).join("\n")).then(
      () => setCopied(true),
      (error: unknown) => setProblem(errorText(error)),
    );

  return (
    <dialog
      ref={dialog}
      aria-labelledby="doctor-title"
      onClose={onClose}
      onClick={(event) => event.target === dialog.current && dialog.current.close()}
      className="m-auto w-[min(36rem,calc(100vw-3rem))] rounded-xl border border-line bg-card p-0 text-ink backdrop:bg-black/70"
    >
      <div className="flex max-h-[calc(100vh-4rem)] flex-col">
        <h2 id="doctor-title" className="border-b border-line px-5 py-4 text-base font-semibold">
          Setup check
        </h2>
        <div className="min-h-40 overflow-y-auto px-5 py-2">
          {problem && <p className="py-3 break-words text-rose-300">{problem}</p>}
          {!report && !problem && <p className="py-3 text-soft">Checking hardware, engines and models…</p>}
          <dl>
            {rows.map(([name, value, good]) => (
              <div key={name} className="grid gap-x-3 gap-y-0.5 sm:grid-cols-[10rem_1fr] border-b border-line py-2.5 last:border-0">
                <dt className="text-soft">{name}</dt>
                <dd className={`min-w-0 break-words ${good ? "" : "text-amber-300"}`}>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
        <div className="flex justify-end gap-2 border-t border-line px-5 py-4">
          <button type="button" className="btn" disabled={!report} onClick={() => void copy()}>
            <Copy />
            {copied ? "Copied" : "Copy report"}
          </button>
          <button type="button" className="btn btn-primary" onClick={() => dialog.current?.close()}>
            Close
          </button>
        </div>
      </div>
    </dialog>
  );
}

interface Props {
  telemetry: Telemetry | null;
  config: ConfigView | null;
  overview: Overview | null;
  info: AppInfo | null;
  attempt: Attempt;
  refreshInfo: () => Promise<unknown>;
  onOpen: (tab: Tab) => void;
}

export default function DashboardView({ telemetry, config, overview, info, attempt, refreshInfo, onOpen }: Props) {
  const [working, setWorking] = useState<string | null>(null);
  const [testing, setTesting] = useState<Role | null>(null);
  const [doctor, setDoctor] = useState(false);
  const [guide, setGuide] = useState<boolean | null>(null);

  const act = async (name: string, work: () => Promise<unknown>, done?: string) => {
    setWorking(name);
    await attempt(work, done);
    setWorking(null);
  };
  const freeVram = async () => {
    setWorking("free");
    let text = "";
    const worked = await attempt(async () => {
      text = await api.freeVram();
    });
    if (worked) await attempt(async () => undefined, text);
    setWorking(null);
  };

  const state = telemetry?.state ?? "stopped";
  const running = state === "running";
  const on = running || state === "starting";
  const external = telemetry?.external ?? false;
  const locked = working !== null || state === "stopping" || telemetry === null;
  const gpu = telemetry?.gpu ?? null;
  const externalHint = external ? "It was started outside this app" : undefined;

  const cards = ROLES.flatMap((role) => {
    const path = config?.form.models[role]?.path;
    return path ? [{ roles: [role] as Role[], path, model: modelName(path), missing: overview !== null && !overview.installed.some((model) => samePath(model.path, path)) }] : [];
  });
  const [first, second] = cards;
  const shown = first && second && samePath(first.path, second.path) ? [{ ...first, roles: [...ROLES] as Role[] }] : cards;
  const installed = info === null || info.localforgePath !== null;
  const chosen = cards.length > 0 && !cards.some((card) => card.missing);
  const connected = info?.opencodeConnected ?? false;
  const ready = chosen && running && connected;
  const showGuide = guide ?? !ready;
  const names = cards.map((card) => `${card.model} (${card.roles[0]})`);

  const connect = () =>
    act("connect", async () => {
      await api.syncOpencode();
      await refreshInfo();
    }, "OpenCode is connected. If it is open, close it and open it again to see the models.");

  return (
    <div className="overflow-y-auto">
      <div className="page">
        <section className="card p-4">
          <h1 className="text-base">
            <StatusBadge state={state} />
          </h1>
          {(running || state === "stopped") && !external && (
            <p className="mt-2 text-soft">
              {!installed && !running
                ? "The LocalForge program was not found. Choose it under Programs and folders."
                : !chosen && config !== null
                ? "Choose a model first. Then LocalForge can work for you."
                : !running
                  ? "Press Start to use your models in OpenCode."
                  : connected
                    ? "Your models are ready. Open OpenCode and type what you want to build."
                    : "Your models are ready. Connect OpenCode below to use them."}
            </p>
          )}
          {telemetry?.message && (
            <p className={`mt-2 max-h-24 overflow-y-auto break-words ${state === "failed" ? "text-rose-300" : "text-soft"}`}>{telemetry.message}</p>
          )}
          {external && <p className="mt-2 text-soft">Started outside this app, so stop or restart it where it was started.</p>}
          {telemetry?.warnings.map((warning) => (
            <p key={warning} className="mt-2 break-words text-amber-300">
              {warning}
            </p>
          ))}
          <div className="mt-4 flex flex-wrap gap-2">
            {!installed && !on && (
              <button type="button" className="btn btn-primary" onClick={() => onOpen("models")}>
                <SlidersHorizontal />
                Choose the program
              </button>
            )}
            {!on && installed && (
              <button type="button" className={`btn ${chosen ? "btn-primary" : ""}`} disabled={locked} onClick={() => void act("start", api.startServer)}>
                <Play />
                Start LocalForge
              </button>
            )}
            <button
              type="button"
              className={`btn ${ready ? "btn-primary" : ""}`}
              disabled={working !== null}
              onClick={() => void act("opencode", api.openOpencode, "Opening OpenCode.")}
            >
              <ExternalLink />
              Open OpenCode
            </button>
            {on && (
              <>
                <button type="button" className="btn" disabled={locked || external} title={externalHint} onClick={() => void act("restart", api.restartServer)}>
                  <RotateCw />
                  Restart
                </button>
                <button type="button" className="btn" disabled={locked || external} title={externalHint} onClick={() => void act("stop", api.stopServer)}>
                  <Square />
                  Stop
                </button>
              </>
            )}
          </div>
        </section>

        <section className="card overflow-hidden">
          <button
            type="button"
            aria-expanded={showGuide}
            onClick={() => setGuide(!showGuide)}
            className="flex w-full cursor-pointer items-center justify-between gap-3 px-4 py-3.5 text-left transition-colors hover:bg-raised"
          >
            <h2 className="heading">How to use LocalForge</h2>
            <ChevronDown className={`size-4 shrink-0 transition-transform ${showGuide ? "rotate-180" : ""}`} aria-hidden />
          </button>
          {showGuide && (
            <ol>
              <Step number={1} done={chosen} title="Choose a model, the AI that does the work">
                {!chosen && (
                  <button type="button" className={`btn ${installed ? "btn-primary" : ""}`} onClick={() => onOpen("get")}>
                    <Download />
                    Get models
                  </button>
                )}
              </Step>
              <Step number={2} done={connected} title="Connect OpenCode, the app where you type">
                {!connected && (
                  <button type="button" className={`btn ${chosen && on ? "btn-primary" : ""}`} disabled={working !== null || info === null} onClick={() => void connect()}>
                    <Link />
                    {working === "connect" ? "Connecting…" : "Connect"}
                  </button>
                )}
              </Step>
              <Step number={3} done={running} title="Start LocalForge with the button above">
                {null}
              </Step>
              <Step number={4} done={false} title="Ask for what you want in OpenCode">
                {names.length > 0 && (
                  <p className="-mt-2 w-full pb-1.5 text-xs text-soft">
                    Pick{" "}
                    {names.map((name, i) => (
                      <span key={name}>
                        {i > 0 && " or "}
                        <strong className="font-semibold text-ink">{name}</strong>
                      </span>
                    ))}{" "}
                    in its model list. Use the planner to think a task through, and the builder to change the code.
                  </p>
                )}
              </Step>
            </ol>
          )}
        </section>

        {shown.length > 0 && (
          <section>
            <h2 className="heading mb-3">{shown.length > 1 ? "Your models" : "Your model"}</h2>
            <div className={`grid gap-4 ${shown.length > 1 ? "sm:grid-cols-2" : ""}`}>
              {shown.map((card) => (
                <ModelCard key={card.roles.join()} {...card} telemetry={telemetry} busy={testing} setBusy={setTesting} onOpen={onOpen} />
              ))}
            </div>
          </section>
        )}

        <section>
          <h2 className="heading mb-3">Memory</h2>
          <div className="grid gap-4 sm:grid-cols-2">
            <Memory
              title={gpu?.unified ? "Memory for models" : "Graphics card"}
              used={gpu?.usedMib ?? 0}
              total={gpu?.totalMib ?? 0}
              note={
                !gpu
                  ? "No graphics card found. Models run on the processor, which is slow."
                  : `${gpu.name}${gpu.totalMib ? "" : " does not report its memory"}${gpu.isBlackwell ? ", with Blackwell Turbo" : ""}.${telemetry?.vramHeld ? " Image generation is using it now." : ""}`
              }
            >
              <button type="button" className="btn" disabled={locked || !running} title="Unloads the model, for example before a game. It loads again with your next message." onClick={() => void freeVram()}>
                <MemoryStick />
                {working === "free" ? "Unloading…" : "Unload the model"}
              </button>
            </Memory>
            <Memory
              title="Computer"
              used={telemetry?.ramUsedMib ?? 0}
              total={telemetry?.ramTotalMib ?? 0}
              note="When this is nearly full, models read from the disk and get slow. Close programs you do not need."
            />
          </div>
        </section>

        <section className="card flex flex-wrap items-center justify-between gap-3 p-4">
          <div className="min-w-0">
            <h2 className="heading">Something not working?</h2>
            <p className="mt-0.5 text-xs text-soft">Checks your hardware, programs and model files.</p>
          </div>
          <button type="button" className="btn" onClick={() => setDoctor(true)}>
            <Stethoscope />
            Check my setup
          </button>
        </section>
      </div>
      {doctor && <Doctor url={telemetry?.url ?? ""} onClose={() => setDoctor(false)} />}
    </div>
  );
}

import { Copy, ExternalLink, Gauge, MemoryStick, Play, RotateCw, Square, Stethoscope, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import type { Attempt } from "../App";
import { api, copyText, errorText, gigabytes, type BenchResult, type DoctorReport, type Role, type Telemetry } from "../lib/api";
import StatusBadge from "./StatusBadge";

const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);
const engineName = (engine: string) => (engine === "basalt" ? "Basalt" : engine);

function Tile({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="card flex min-w-0 flex-col p-4">
      <h2 className="label">{title}</h2>
      {children}
    </section>
  );
}

function Big({ children }: { children: ReactNode }) {
  return <p className="mt-1 truncate font-mono text-xl font-semibold tabular-nums">{children}</p>;
}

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

function Note({ children }: { children: ReactNode }) {
  return <p className="mt-2 text-xs text-soft">{children}</p>;
}

function Bench({ role, enabled, busy, setBusy }: { role: Role; enabled: boolean; busy: Role | null; setBusy: (role: Role | null) => void }) {
  const [result, setResult] = useState<BenchResult | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [seconds, setSeconds] = useState(0);
  const running = busy === role;

  useEffect(() => {
    if (!running) return;
    const started = Date.now();
    setSeconds(0);
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 250);
    return () => clearInterval(timer);
  }, [running]);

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

  return (
    <section className="card min-w-0 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="heading">{capital(role)}</h3>
        {running ? (
          <button type="button" className="btn" onClick={() => void api.cancelBench()}>
            <X />
            Cancel
          </button>
        ) : (
          <button type="button" className="btn" disabled={!enabled || busy !== null} onClick={() => void run()}>
            <Gauge />
            Benchmark {capital(role)}
          </button>
        )}
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-3">
        <div>
          <dt className="label">First token</dt>
          <dd className="mt-0.5 font-mono text-lg font-semibold tabular-nums">{result ? `${result.firstTokenSec.toFixed(2)} s` : "–"}</dd>
        </div>
        <div>
          <dt className="label">Speed</dt>
          <dd className="mt-0.5 font-mono text-lg font-semibold tabular-nums">{result ? `${result.tokensPerSec.toFixed(1)} tok/s` : "–"}</dd>
        </div>
      </dl>
      <p className={`mt-2 text-xs break-words ${problem ? "text-rose-300" : "text-soft"}`} aria-live="polite">
        {running
          ? `Running for ${seconds} s. Loading the model can take a few minutes.`
          : (problem ?? (result ? `Measured over ${result.tokens} tokens. First token includes any model load.` : "Loads this model first if it is not in memory."))}
      </p>
    </section>
  );
}

function doctorRows(report: DoctorReport): [string, string, boolean][] {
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
    ["Recommended preset", report.recommended_preset, true],
    ["Config file", report.config ?? "None. Using the defaults", report.config !== null],
    ["llama-server", report.llama_server ?? "Not found", report.llama_server !== null],
    ["Basalt", report.basalt ?? "Not found (optional)", true],
    ["ComfyUI", report.comfyui ? "Running" : "Not running (optional)", true],
    ["Server", report.router ? "Running" : "Not running", report.router],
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

function Doctor({ onClose }: { onClose: () => void }) {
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

  const rows = report ? doctorRows(report) : [];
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
          Doctor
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

export default function DashboardView({ telemetry, attempt }: { telemetry: Telemetry | null; attempt: Attempt }) {
  const [working, setWorking] = useState<string | null>(null);
  const [benching, setBenching] = useState<Role | null>(null);
  const [doctor, setDoctor] = useState(false);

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
  const externalHint = external ? "This server was started outside this app" : undefined;

  return (
    <div className="flex flex-col gap-4 overflow-y-auto p-5">
      <section className="card p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <h1 className="text-base">
            <StatusBadge state={state} />
          </h1>
          {running && <span className="truncate font-mono text-xs text-soft select-text">{telemetry?.url}/v1</span>}
        </div>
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
          {on ? (
            <button type="button" className="btn" disabled={locked || external} title={externalHint} onClick={() => void act("stop", api.stopServer)}>
              <Square />
              Stop
            </button>
          ) : (
            <button type="button" className="btn btn-primary" disabled={locked} onClick={() => void act("start", api.startServer)}>
              <Play />
              Start
            </button>
          )}
          <button type="button" className="btn" disabled={locked || external || !on} title={externalHint} onClick={() => void act("restart", api.restartServer)}>
            <RotateCw />
            Restart
          </button>
          <button type="button" className="btn" disabled={working !== null} onClick={() => void act("opencode", api.openOpencode, "Opening OpenCode.")}>
            <ExternalLink />
            Open OpenCode
          </button>
          <button type="button" className="btn" disabled={locked || !running} onClick={() => void freeVram()}>
            <MemoryStick />
            {working === "free" ? "Freeing…" : "Free VRAM"}
          </button>
        </div>
      </section>

      <div className="grid gap-4 sm:grid-cols-2">
        <Tile title="Active model">
          <Big>{telemetry?.activeRole ? capital(telemetry.activeRole) : telemetry?.vramHeld ? "Studio" : "Idle"}</Big>
          <Note>
            {telemetry?.engine
              ? `${engineName(telemetry.engine)}, context ${(telemetry.maxContext ?? 0).toLocaleString("en-US")}${telemetry.inflight ? ", answering now" : ""}`
              : telemetry?.vramHeld
                ? "Image generation is using the GPU"
                : running
                  ? "A model loads with the first message"
                  : "The server is not running"}
          </Note>
        </Tile>
        <Tile title="Compute tier">
          <Big>{telemetry?.tier ? capital(telemetry.tier) : "–"}</Big>
          <Note>
            <span className={`mr-1.5 inline-block size-2 rounded-full ${gpu?.isBlackwell ? "bg-emerald-400" : "bg-zinc-500"}`} aria-hidden />
            Blackwell Turbo {gpu?.isBlackwell ? "supported" : "not available"}
          </Note>
        </Tile>
        <Tile title={gpu?.unified ? "Unified memory for models" : "VRAM"}>
          <Big>{gpu?.totalMib ? `${gigabytes(gpu.usedMib)} / ${gigabytes(gpu.totalMib)}` : "–"}</Big>
          <Meter label="VRAM in use" used={gpu?.usedMib ?? 0} total={gpu?.totalMib ?? 0} />
          <Note>
            {!gpu
              ? "No GPU numbers available"
              : !gpu.totalMib
                ? `${gpu.name} does not report its memory`
                : `${gpu.freeMib.toLocaleString("en-US")} MiB free${gpu.live ? "" : " at the last check"}. ${gpu.name}`}
          </Note>
        </Tile>
        <Tile title="Host RAM">
          <Big>{telemetry?.ramTotalMib ? `${gigabytes(telemetry.ramUsedMib)} / ${gigabytes(telemetry.ramTotalMib)}` : "–"}</Big>
          <Meter label="RAM in use" used={telemetry?.ramUsedMib ?? 0} total={telemetry?.ramTotalMib ?? 0} />
          <Note>{telemetry?.ramTotalMib ? `${(telemetry.ramTotalMib - telemetry.ramUsedMib).toLocaleString("en-US")} MiB free` : "Reading…"}</Note>
        </Tile>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h2 className="heading">Quick actions</h2>
        <button type="button" className="btn" onClick={() => setDoctor(true)}>
          <Stethoscope />
          Run Doctor
        </button>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Bench role="builder" enabled={running} busy={benching} setBusy={setBenching} />
        <Bench role="planner" enabled={running} busy={benching} setBusy={setBenching} />
      </div>
      {doctor && <Doctor onClose={() => setDoctor(false)} />}
    </div>
  );
}

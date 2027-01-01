import { Check, Download, ExternalLink, Gauge, Link, MemoryStick, Play, RotateCw, SlidersHorizontal, Square } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

import type { Attempt } from "../App";
import { api, diskSize, errorText, gigabytes, modelName, ROLES, samePath, titleFor, type AppInfo, type BenchResult, type ConfigView, type EngineInfo, type Overview, type Role, type Telemetry } from "../lib/api";
import { ENGINES, type Downloads } from "../lib/downloads";
import type { Tab } from "./Sidebar";
import StatusBadge from "./StatusBadge";
import { Page, Progress, Row, Section, StopButton } from "./ui";

const ROLE_TITLES: Record<Role, string> = { planner: "Planner", builder: "Builder" };

function Meter({ label, used, total }: { label: string; used: number; total: number }) {
  const share = total > 0 ? Math.min(100, (used / total) * 100) : 0;
  const color = share >= 95 ? "bg-rose-400" : share >= 85 ? "bg-amber-400" : "bg-emerald-400";
  return (
    <div className="w-full">
      <p className="hint text-right tabular-nums">{total ? `${gigabytes(used)} of ${gigabytes(total)} in use` : "Unknown"}</p>
      <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share)} className="mt-1.5 h-2 overflow-hidden rounded-full bg-zinc-800">
        <div className={`h-full rounded-full transition-[width] duration-500 ${color}`} style={{ width: `${share}%` }} />
      </div>
    </div>
  );
}

/** One setup step. Only the next one to do has a green button. */
function Step({ number, done, title, hint, below, children }: { number: number; done: boolean; title: string; hint: string; below?: ReactNode; children: ReactNode }) {
  return (
    <Row
      title={
        <>
          <span className={`flex size-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${done ? "bg-emerald-400 text-zinc-950" : "border border-line bg-raised"}`}>
            {done ? <Check className="size-3.5" role="img" aria-label="Done" /> : number}
          </span>
          {title}
        </>
      }
      hint={done ? undefined : <span className="block pl-8">{hint}</span>}
      below={below}
    >
      {done ? null : children}
    </Row>
  );
}

function SpeedTest({ role, title, path, running, busy, setBusy }: { role: Role; title: string; path: string; running: boolean; busy: Role | null; setBusy: (role: Role | null) => void }) {
  const [result, setResult] = useState<BenchResult | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [seconds, setSeconds] = useState(0);
  const testing = busy === role;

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
  const hint = testing ? (
    `Testing for ${seconds} s. Loading the model can take a few minutes.`
  ) : problem ? (
    <span className="text-rose-300">{problem}</span>
  ) : result ? (
    <>
      <strong className="font-semibold text-ink tabular-nums">{result.tokensPerSec.toFixed(1)} tokens a second</strong>, first word after {result.firstTokenSec.toFixed(1)} s
    </>
  ) : running ? (
    "Writes a short answer and measures it."
  ) : (
    "Start LocalForge first."
  );
  return (
    <Row title={title} hint={<span aria-live="polite">{hint}</span>}>
      {testing ? (
        <StopButton onClick={() => void api.cancelBench()} />
      ) : (
        <button type="button" className="btn" disabled={!running || busy !== null} onClick={() => void run()}>
          <Gauge />
          Test speed
        </button>
      )}
    </Row>
  );
}

interface Props {
  telemetry: Telemetry | null;
  config: ConfigView | null;
  overview: Overview | null;
  engines: EngineInfo[] | null;
  info: AppInfo | null;
  downloads: Downloads;
  attempt: Attempt;
  refreshInfo: () => Promise<unknown>;
  installEngines: (again: boolean) => Promise<void>;
  connect: () => Promise<void>;
  onOpen: (tab: Tab) => void;
}

export default function DashboardView({ telemetry, config, overview, engines, info, downloads, attempt, refreshInfo, installEngines, connect, onOpen }: Props) {
  const [working, setWorking] = useState<string | null>(null);
  const [testing, setTesting] = useState<Role | null>(null);

  const act = async (name: string, work: () => Promise<unknown>, done?: string) => {
    setWorking(name);
    await attempt(work, done);
    setWorking(null);
  };

  const state = telemetry?.state ?? "stopped";
  const running = state === "running";
  const on = running || state === "starting";
  const external = telemetry?.external ?? false;
  const locked = working !== null || state === "stopping" || telemetry === null;
  const externalHint = external ? "It was started outside this app" : undefined;
  const gpu = telemetry?.gpu ?? null;

  const models = config?.form.models ?? {};
  const cards = ROLES.flatMap((role) => {
    const path = models[role]?.path;
    return path ? [{ role, path, missing: overview !== null && !overview.installed.some((model) => samePath(model.path, path)) }] : [];
  });
  const [first, second] = cards;
  const single = first && second && samePath(first.path, second.path);
  const shown = single ? [first] : cards;

  const program = info === null || info.localforgePath !== null;
  const job = downloads.jobs[ENGINES];
  const hasEngines = engines === null || (engines.length > 0 && engines.every((engine) => engine.path));
  const chosen = cards.length > 0 && !cards.some((card) => card.missing);
  const hasApp = info === null || info.opencodeApp !== null;
  const connected = info?.opencodeConnected ?? false;
  const known = info !== null && config !== null && overview !== null && engines !== null;
  const ready = hasEngines && chosen && hasApp && connected;
  // The first step that is not done yet.
  const next = !hasEngines ? 1 : !chosen ? 2 : !hasApp || !connected ? 3 : 4;
  const look = (step: number) => `btn ${next === step ? "btn-primary" : ""}`;

  const sentence = !program
    ? "The LocalForge program was not found. Install LocalForge Desktop again."
    : external
      ? "Started outside this app, so stop or restart it where it was started."
      : !known
        ? "Checking your setup…"
        : !ready
          ? "Follow the steps below. It takes a few minutes, and only once."
          : running
            ? "Your models are ready. Open OpenCode and type what you want to build."
            : on
              ? "One moment…"
              : "Press Start to use your models in OpenCode.";
  const loaded = running && telemetry?.activeRole;
  const names = ROLES.map((role) => titleFor(models, role));

  return (
    <Page title="Home" text="Runs AI models on your own computer, for OpenCode.">
      <section className="card overflow-hidden">
        <Row
          title={
            <span className="text-base">
              <StatusBadge state={state} />
            </span>
          }
          hint={sentence}
          below={
            (telemetry?.message || telemetry?.warnings.length) ? (
              <div className="grid gap-1.5">
                {telemetry.message && <p className={`max-h-24 overflow-y-auto text-xs break-words ${state === "failed" ? "text-rose-300" : "text-soft"}`}>{telemetry.message}</p>}
                {telemetry.warnings.map((warning) => (
                  <p key={warning} className="text-xs break-words text-amber-300">
                    {warning}
                  </p>
                ))}
              </div>
            ) : undefined
          }
        >
          {on ? (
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
          ) : (
            <button type="button" className={`btn ${ready ? "btn-primary" : ""}`} disabled={locked || !program || !chosen} title={chosen ? undefined : "Choose a model first"} onClick={() => void act("start", api.startServer)}>
              <Play />
              Start
            </button>
          )}
        </Row>
        {ready && (
          <Row
            title="OpenCode"
            hint={
              <>
                Choose <strong className="font-semibold text-ink">{names[0]}</strong> to plan, or <strong className="font-semibold text-ink">{names[1]}</strong> to write code.
              </>
            }
          >
            <button type="button" className={`btn ${running ? "btn-primary" : ""}`} disabled={working !== null} onClick={() => void act("opencode", api.openOpencode, "Opening OpenCode.")}>
              <ExternalLink />
              Open OpenCode
            </button>
          </Row>
        )}
      </section>

      {known && !ready && (
        <Section title="Set up LocalForge" hint="Do these from top to bottom. The green button is always the next one.">
          <Step
            number={1}
            done={hasEngines}
            title="Install the engines"
            hint={`The programs that run the models, ${diskSize((engines ?? []).filter((engine) => !engine.path).reduce((sum, engine) => sum + engine.size, 0))} at most.`}
            below={job && !hasEngines ? <Progress job={job} label="Installing the engines" /> : undefined}
          >
            {job?.state === "running" ? (
              <StopButton onClick={() => downloads.stop(ENGINES)} />
            ) : (
              <button type="button" className={look(1)} onClick={() => void installEngines(false)}>
                <Download />
                {job ? "Try again" : "Install"}
              </button>
            )}
          </Step>
          <Step number={2} done={chosen} title="Get a model" hint="The AI that does the work. The first in the list suits your computer best.">
            <button type="button" className={look(2)} onClick={() => onOpen(overview?.installed.length ? "models" : "get")}>
              <Download />
              {overview?.installed.length ? "Choose a model" : "Get models"}
            </button>
          </Step>
          <Step number={3} done={hasApp && connected} title={hasApp ? "Connect OpenCode" : "Install OpenCode"} hint="The free app where you type what you want.">
            {hasApp ? (
              <button type="button" className={look(3)} disabled={working !== null} onClick={() => void act("connect", connect)}>
                <Link />
                {working === "connect" ? "Connecting…" : "Connect"}
              </button>
            ) : (
              <>
                <button type="button" className="btn" disabled={working !== null} onClick={() => void refreshInfo()}>
                  Check again
                </button>
                <button type="button" className={look(3)} disabled={working !== null} onClick={() => void act("app", api.installOpencode, "OpenCode is installed.").then(refreshInfo)}>
                  <Download />
                  {working === "app" ? "Installing…" : "Install"}
                </button>
              </>
            )}
          </Step>
        </Section>
      )}

      {shown.length > 0 && (
        <Section title={shown.length > 1 ? "Your models" : "Your model"}>
          {shown.map(({ role, path, missing }) => {
            const active = loaded && (single || telemetry.activeRole === role);
            return (
              <Row
                key={role}
                title={modelName(path)}
                hint={
                  missing ? (
                    <span className="text-amber-300">The model file is missing. Choose another one.</span>
                  ) : (
                    `${single ? "Plans and builds" : ROLE_TITLES[role]}. ${active ? (telemetry.inflight ? "Answering now." : "Loaded and ready.") : running ? "Loads with your first message." : "Starts when LocalForge is on."}`
                  )
                }
              >
                <button type="button" className="btn" onClick={() => onOpen("models")}>
                  <SlidersHorizontal />
                  Change
                </button>
              </Row>
            );
          })}
          {shown
            .filter((card) => !card.missing)
            .map(({ role, path }) => (
              <SpeedTest key={role} role={role} path={path} title={single ? "Speed" : `Speed of the ${role}`} running={running} busy={testing} setBusy={setTesting} />
            ))}
        </Section>
      )}

      <Section title="Memory">
        <Row title={gpu?.unified ? "Memory for models" : "Graphics card"} hint={gpu ? `${gpu.name}${telemetry?.vramHeld ? ". Image generation is using it now" : ""}` : "None found. Models run on the processor, which is slow."}>
          <Meter label="Graphics memory in use" used={gpu?.usedMib ?? 0} total={gpu?.totalMib ?? 0} />
        </Row>
        <Row title="Computer" hint="When it is nearly full, models get slow. Close programs you do not need.">
          <Meter label="Computer memory in use" used={telemetry?.ramUsedMib ?? 0} total={telemetry?.ramTotalMib ?? 0} />
        </Row>
        <Row title="Need the memory for a game?" hint="The model loads again with your next message.">
          <button
            type="button"
            className="btn"
            disabled={locked || !running}
            onClick={() => void act("free", async () => void (await attempt(async () => undefined, await api.freeVram())))}
          >
            <MemoryStick />
            {working === "free" ? "Unloading…" : "Unload model"}
          </button>
        </Row>
      </Section>
    </Page>
  );
}

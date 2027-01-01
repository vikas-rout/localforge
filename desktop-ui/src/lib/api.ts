/** Typed wrappers around the Rust commands, with sample data when the page runs in a plain browser. */
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";

export type ServerState = "stopped" | "starting" | "running" | "stopping" | "failed";
export type Engine = "auto" | "basalt" | "llama-server";
export const ROLES = ["planner", "builder"] as const;
export type Role = (typeof ROLES)[number];

export interface Gpu {
  name: string;
  vendor: string;
  totalMib: number;
  usedMib: number;
  freeMib: number;
  computeCap: number;
  isBlackwell: boolean;
  unified: boolean;
  live: boolean;
}

export interface Telemetry {
  state: ServerState;
  external: boolean;
  message: string | null;
  url: string;
  version: string | null;
  engine: string | null;
  activeRole: string | null;
  maxContext: number | null;
  inflight: number;
  vramHeld: boolean;
  warnings: string[];
  tier: string | null;
  gpu: Gpu | null;
  ramTotalMib: number;
  ramUsedMib: number;
}

export type Level = "INFO" | "WARN" | "ERROR";

export interface LogLine {
  id: number;
  source: string;
  level: Level;
  text: string;
}

export interface ModelForm {
  engine: Engine;
  path: string;
  fallbackPath: string;
  maxContext: number;
  isMoe: boolean;
  temperature: number;
}

export interface ConfigForm {
  basaltBinary: string;
  llamaBinary: string;
  minReserveMib: number;
  models: Partial<Record<Role, ModelForm>>;
}

export interface ConfigView {
  path: string;
  exists: boolean;
  form: ConfigForm;
}

export interface Preset {
  name: string;
  description: string;
  form: ConfigForm;
}

export interface Settings {
  localforgePath: string;
  configPath: string;
  startMinimized: boolean;
  autoStartServer: boolean;
  autoLaunchOpencode: boolean;
  closeToTray: boolean;
}

export interface AppInfo {
  version: string;
  localforgePath: string | null;
  opencodeApp: string | null;
  configPath: string;
  configExists: boolean;
  opencodeConfigPath: string;
  opencodeConfigExists: boolean;
}

export interface BenchResult {
  model: Role;
  firstTokenSec: number;
  tokens: number;
  tokensPerSec: number;
}

export interface DoctorReport {
  version: string;
  config: string | null;
  recommended_preset: string;
  llama_server: string | null;
  basalt: string | null;
  comfyui: boolean;
  router: boolean;
  hardware: {
    name: string;
    vendor: string;
    gpu_available: boolean;
    total_mib: number;
    free_mib: number;
    ram_mib: number;
    compute_cap: number;
    is_blackwell: boolean;
  };
  models: Record<string, { path: string | null; exists: boolean; max_context: number; tier: string }>;
}

interface Events {
  telemetry: Telemetry;
  logs: LogLine[];
  autostart: boolean;
  problem: string;
}

const native = isTauri();

function call<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  return native ? invoke<T>(command, args) : (mock(command, args) as Promise<T>);
}

export function on<K extends keyof Events>(name: K, handler: (payload: Events[K]) => void): () => void {
  if (!native) {
    const wrapped = (event: Event) => handler((event as CustomEvent<Events[K]>).detail);
    window.addEventListener(`mock-${name}`, wrapped);
    return () => window.removeEventListener(`mock-${name}`, wrapped);
  }
  const ready = listen<Events[K]>(name, (event) => handler(event.payload));
  return () => void ready.then((stop) => stop());
}

export const api = {
  snapshot: () => call<{ telemetry: Telemetry; logs: LogLine[] }>("snapshot"),
  startServer: () => call<void>("start_server"),
  stopServer: () => call<void>("stop_server"),
  restartServer: () => call<void>("restart_server"),
  freeVram: () => call<string>("free_vram"),
  clearLogs: () => call<void>("clear_logs"),
  loadConfig: () => call<ConfigView>("load_config"),
  saveConfig: (form: ConfigForm) => call<void>("save_config", { form }),
  listPresets: () => call<Preset[]>("list_presets"),
  getSettings: () => call<{ settings: Settings; autostart: boolean }>("get_settings"),
  saveSettings: (settings: Settings) => call<void>("save_settings", { settings }),
  setAutostart: (enabled: boolean) => call<void>("change_autostart", { enabled }),
  appInfo: () => call<AppInfo>("app_info"),
  reveal: (target: "config" | "opencode") => call<void>("reveal", { target }),
  syncOpencode: () => call<string>("sync_opencode"),
  runDoctor: () => call<DoctorReport>("run_doctor"),
  runBench: (model: Role) => call<BenchResult>("run_bench", { model }),
  cancelBench: () => call<void>("cancel_bench"),
  openOpencode: () => call<void>("open_opencode"),
};

/** Native file picker. Gives null when it is cancelled. */
export async function pickFile(title: string, extensions?: string[]): Promise<string | null> {
  if (!native) return window.prompt(title);
  const filters = extensions ? [{ name: extensions.map((e) => `.${e}`).join(", "), extensions }] : [];
  return open({ title, filters, multiple: false, directory: false });
}

export async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Some Linux and macOS web views refuse the clipboard API.
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    const copied = document.execCommand("copy");
    area.remove();
    if (!copied) throw new Error("The text could not be copied.");
  }
}

export const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** 15384 MiB is shown as 15.0 GB. */
export const gigabytes = (mib: number): string => `${(mib / 1024).toFixed(1)} GB`;

// -- sample data for `npm run dev` without Tauri ------------------------------------------------------
// Open with ?state=stopped, failed, external, idle or nogpu to see the other states.

const off = (scene: string) => ["stopped", "failed", "idle"].includes(scene);
const scene = native ? "" : (new URLSearchParams(window.location.search).get("state") ?? "");

const sample = {
  telemetry: {
    state: scene === "stopped" ? "stopped" : scene === "failed" ? "failed" : "running",
    external: scene === "external",
    message: scene === "failed" ? "The server stopped. invalid config ~/.config/localforge/localforge.yaml: models.builder.engine: Input should be 'auto', 'basalt' or 'llama-server'" : null,
    url: "http://127.0.0.1:8080",
    version: "0.1.0",
    engine: off(scene) ? null : "basalt",
    activeRole: off(scene) ? null : "builder",
    maxContext: off(scene) ? null : 131072,
    inflight: off(scene) ? 0 : 1,
    vramHeld: false,
    warnings: [],
    tier: "standard",
    gpu:
      scene === "nogpu"
        ? null
        : { name: "Example GPU 16 GB", vendor: "nvidia", totalMib: 16311, usedMib: 13120, freeMib: 2900, computeCap: 12, isBlackwell: true, unified: false, live: true },
    ramTotalMib: 65280,
    ramUsedMib: 31900,
  } as Telemetry,
  config: {
    path: "~/.config/localforge/localforge.yaml",
    exists: true,
    form: {
      basaltBinary: "basalt",
      llamaBinary: "llama-server",
      minReserveMib: 1024,
      models: {
        planner: { engine: "llama-server", path: "~/models/planner.gguf", fallbackPath: "", maxContext: 32768, isMoe: false, temperature: 0.3 },
        builder: { engine: "basalt", path: "~/models/builder.basalt", fallbackPath: "~/models/builder.gguf", maxContext: 131072, isMoe: true, temperature: 0.6 },
      },
    },
  } as ConfigView,
  settings: {
    localforgePath: "",
    configPath: "",
    startMinimized: true,
    autoStartServer: true,
    autoLaunchOpencode: false,
    closeToTray: true,
  } as Settings,
  autostart: false,
  logs: [] as LogLine[],
  cancelled: false,
};

const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));
const send = (name: keyof Events, detail: unknown) => window.dispatchEvent(new CustomEvent(`mock-${name}`, { detail }));

function patch(change: Partial<Telemetry>) {
  sample.telemetry = { ...sample.telemetry, ...change };
  send("telemetry", sample.telemetry);
}

function log(source: string, level: Level, text: string) {
  const line = { id: (sample.logs.at(-1)?.id ?? 0) + 1, source, level, text };
  sample.logs = [...sample.logs, line].slice(-500);
  send("logs", [line]);
}

if (!native) {
  for (let i = 0; i < 60; i++) {
    log("server", "INFO", `INFO localforge.engines: starting basalt for builder (context 131072), sample line ${i + 1}`);
  }
  log("server", "WARN", "WARNING localforge.engines: builder: the model file was not found; using llama-server instead");
  log("llama-server-planner", "ERROR", "error: a very long engine line without spaces " + "C:/models/some-folder/".repeat(12));
}

async function mock(command: string, args: Record<string, unknown> = {}): Promise<unknown> {
  await wait(120);
  switch (command) {
    case "snapshot":
      return { telemetry: sample.telemetry, logs: sample.logs };
    case "start_server":
    case "restart_server":
      patch({ state: "starting", message: null, engine: null, activeRole: null, maxContext: null });
      await wait(900);
      patch({ state: "running" });
      return log("server", "INFO", "LocalForge 0.1.0 on http://127.0.0.1:8080/v1");
    case "stop_server":
      patch({ state: "stopping" });
      await wait(600);
      return patch({ state: "stopped", engine: null, activeRole: null, maxContext: null, inflight: 0 });
    case "free_vram":
      patch({ engine: null, activeRole: null, maxContext: null, inflight: 0 });
      return "Model unloaded. It loads again with the next message.";
    case "clear_logs":
      sample.logs = [];
      return;
    case "load_config":
      return structuredClone(sample.config);
    case "save_config":
      sample.config.form = structuredClone(args["form"] as ConfigForm);
      return;
    case "list_presets":
      return ["8gb-universal", "12gb-universal", "16gb-universal", "16gb-blackwell", "24gb-universal", "apple-silicon"].map((name) => {
        const form = structuredClone(sample.config.form);
        for (const model of Object.values(form.models)) Object.assign(model, { maxContext: name.startsWith("8") ? 32768 : 65536, engine: "llama-server" });
        return { name, description: `Sample description of ${name}.`, form };
      });
    case "get_settings":
      return { settings: sample.settings, autostart: sample.autostart };
    case "save_settings":
      sample.settings = args["settings"] as Settings;
      return;
    case "change_autostart":
      sample.autostart = Boolean(args["enabled"]);
      return send("autostart", sample.autostart);
    case "app_info":
      return {
        version: "0.2.1",
        localforgePath: "/usr/local/bin/localforge",
        opencodeApp: "/Applications/OpenCode.app",
        configPath: sample.config.path,
        configExists: true,
        opencodeConfigPath: "~/.config/opencode/opencode.jsonc",
        opencodeConfigExists: false,
      } satisfies AppInfo;
    case "sync_opencode":
      return "wrote ~/.config/opencode/opencode.jsonc";
    case "cancel_bench":
      sample.cancelled = true;
      return;
    case "run_bench":
      sample.cancelled = false;
      for (let i = 0; i < 25; i++) {
        await wait(100);
        if (sample.cancelled) throw "Cancelled.";
      }
      return { model: args["model"], firstTokenSec: 0.42, tokens: 256, tokensPerSec: 61.3 };
    case "run_doctor":
      return {
        version: "0.1.0",
        config: sample.config.path,
        recommended_preset: "16gb-blackwell",
        llama_server: "/usr/local/bin/llama-server",
        basalt: null,
        comfyui: false,
        router: true,
        hardware: { name: "Example GPU 16 GB", vendor: "nvidia", gpu_available: true, total_mib: 16311, free_mib: 15100, ram_mib: 65280, compute_cap: 12, is_blackwell: true },
        models: {
          planner: { path: "~/models/planner.gguf", exists: true, max_context: 32768, tier: "standard" },
          builder: { path: "~/models/builder.basalt", exists: false, max_context: 131072, tier: "standard" },
        },
      } satisfies DoctorReport;
    default:
      return;
  }
}

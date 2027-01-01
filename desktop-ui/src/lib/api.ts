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
  activeModel: string | null;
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
  /** Empty means the model's own default. */
  reasoningEffort: Effort;
  /** Shown in OpenCode. Empty means a name made from the file name. */
  name: string;
  mmproj: string;
  /** 0 means no limit. */
  thinkingBudget: number;
  extraArgs: string[];
}

export type Effort = "" | "low" | "medium" | "high" | "xhigh";
export type Fit = "good" | "slow" | "too-big" | "unsupported";

/** Settings that LocalForge knows to work well for a model. */
export interface ModelSettings {
  engine: Engine;
  is_moe: boolean;
  temperature: number;
  max_context: number;
  reasoning_effort?: Effort;
}

export interface LocalModel {
  path: string;
  file: string;
  name: string;
  size: number;
  fit: Fit;
  settings: ModelSettings | null;
}

export interface HubFile {
  repo: string;
  file: string;
  name: string;
  size: number;
  memory_gb: number;
  fit: Fit;
  about?: string;
  settings?: ModelSettings;
}

export interface Overview {
  folder: string;
  free_disk: number;
  /** The preset that suits this computer. */
  preset: string;
  installed: LocalModel[];
  recommended: HubFile[];
}

export interface HubRepo {
  repo: string;
  downloads: number;
  likes: number;
}

export interface DownloadStep {
  state: "checking" | "downloading" | "reconnecting" | "installing" | "done" | "saved";
  done?: number;
  total?: number;
}

export interface ConfigForm {
  basaltBinary: string;
  llamaBinary: string;
  minReserveMib: number;
  /** Empty means the folder of the current models. */
  modelsDir: string;
  models: Partial<Record<Role, ModelForm>>;
  /** All other settings of the backend by their dotted name, such as "server.port". */
  advanced: Record<string, unknown>;
}

/** A program that runs models. */
export interface EngineInfo {
  id: string;
  title: string;
  job: string;
  path: string | null;
  /** LocalForge installed it, so it can also replace it. */
  managed: boolean;
  version: string | null;
  size: number;
  can_install: boolean;
  note: string | null;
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
  opencodeConnected: boolean;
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
  download: { file: string; step: DownloadStep };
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
  /** With refresh, only the model names and limits change, and only if OpenCode is already connected. */
  syncOpencode: (refresh = false) => call<string>("sync_opencode", { refresh }),
  engineList: () => call<EngineInfo[]>("engine_list"),
  /** Gives false when it was stopped. */
  installEngines: (again: boolean) => call<boolean>("install_engines", { again }),
  installOpencode: () => call<void>("install_opencode"),
  modelOverview: () => call<Overview>("model_overview"),
  searchModels: (query: string) => call<HubRepo[]>("search_models", { query }),
  modelFiles: (repo: string) => call<HubFile[]>("model_files", { repo }),
  /** Gives the path of the model, or null when it was stopped. */
  downloadModel: (repo: string, file: string) => call<string | null>("download_model", { repo, file }),
  cancelDownload: (file: string) => call<void>("cancel_download", { file }),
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

export async function pickFolder(title: string): Promise<string | null> {
  return native ? open({ title, multiple: false, directory: true }) : window.prompt(title);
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

/** 14878690804 bytes is shown as 14.9 GB, as Hugging Face does. */
export const diskSize = (bytes: number): string => (bytes < 1e9 ? `${Math.round(bytes / 1e6)}\u00a0MB` : `${(bytes / 1e9).toFixed(1)}\u00a0GB`);

const forwardSlashes = (path: string) => path.replace(/^([A-Za-z]:)?\\.*/, (found) => found.replaceAll("\\", "/"));

/** The same file, however its path is written. */
export function samePath(a: string, b: string): boolean {
  const [x, y] = [a, b].map((path) => forwardSlashes(path).toLowerCase()) as [string, string];
  if (x === y) return true;
  const [home, full] = x.startsWith("~/") ? [x, y] : [y, x];
  return home.startsWith("~/") && !full.startsWith("~/") && full.endsWith(home.slice(1));
}

/** A readable name for a model file, the same as the server makes. */
export function modelName(path: string): string {
  const stem = (path.split(/[\\/]/).at(-1) ?? "").replace(/\.(gguf|basalt)$/i, "").replace(/-\d{5}-of-\d{5}$/, "");
  const words = stem.split("-").filter(Boolean);
  const end = words.findIndex((word, i) => i > 0 && /^(UD|NVFP4|MXFP\d|STQ|I?Q\d.*|TQ\d.*|BF16|F16|FP8|F32|QUASAR|Instruct|it|GGUF|\d{4})$/i.test(word));
  return (end < 0 ? words : words.slice(0, end)).join(" ") || stem;
}

/** The form entry for a model file, with settings that suit it. */
export function modelForm(path: string, known: ModelSettings | null, installed: LocalModel[]): ModelForm {
  const basalt = /\.basalt$/i.test(path);
  const spare = installed.find((model) => /\.gguf$/i.test(model.file) && model.fit === "good");
  return {
    engine: known?.engine ?? "auto",
    path,
    fallbackPath: basalt ? (spare?.path ?? "") : "",
    maxContext: known?.max_context ?? 65536,
    // Names such as 35B-A3B say that only 3 of 35 billion values work at a time.
    isMoe: known?.is_moe ?? /\d+B-A[\d.]+B/i.test(path),
    temperature: known?.temperature ?? 0.6,
    reasoningEffort: known?.reasoning_effort ?? "",
    name: "",
    mmproj: "",
    thinkingBudget: 0,
    extraArgs: [],
  };
}

const ROLE_NAMES: Record<Role, string> = { planner: "planner", builder: "builder" };

/** The name of a role's model in OpenCode, the same as the server makes. */
export function titleFor(models: ConfigForm["models"], role: Role): string {
  const display = (one: Role) => models[one]?.name.trim() || modelName(models[one]?.path || models[one]?.fallbackPath || "");
  const own = models[role]?.name.trim();
  const other = display(role === "planner" ? "builder" : "planner");
  if (own && own !== other) return own;
  return display(role) ? `${display(role)} (${ROLE_NAMES[role]})` : "";
}

/** True when only the names differ, so the server can go on without loading the model again. */
export function onlyNamesDiffer(a: ConfigForm, b: ConfigForm): boolean {
  const plain = (form: ConfigForm) => JSON.stringify({ ...form, models: Object.entries(form.models).map(([role, model]) => [role, { ...model, name: "" }]) });
  return plain(a) === plain(b);
}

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
    activeModel: off(scene) ? null : "Qwen4 35B A3B",
    maxContext: off(scene) ? null : 131072,
    inflight: off(scene) ? 0 : 1,
    vramHeld: false,
    warnings: scene === "slow" ? ["Qwen4 35B A3B does not fit in memory: 9.4 GB of it is read from the disk, so answers are slow. Close other programs and restart LocalForge, or choose a smaller model."] : [],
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
      modelsDir: "",
      models:
        scene === "new"
          ? {}
          : {
              planner: { engine: "llama-server", path: "~/models/Devstral-Small-2-24B-Instruct-2512-Q3_K_XL.gguf", fallbackPath: "", maxContext: 32768, isMoe: false, temperature: 0.3, reasoningEffort: "", name: "", mmproj: "", thinkingBudget: 0, extraArgs: [] },
              builder: { engine: "basalt", path: "~/models/Qwen4-35B-A3B-NVFP4.basalt", fallbackPath: "", maxContext: 131072, isMoe: true, temperature: 0.6, reasoningEffort: "", name: "", mmproj: "", thinkingBudget: 0, extraArgs: [] },
            },
      advanced: {
        "server.host": "127.0.0.1",
        "server.port": 8080,
        "basalt.port": 8081,
        "llama_server.port": 8082,
        "llama_server.extra_args": [],
        "hardware.vram_total_mib": null,
        "studio.comfyui_url": "http://127.0.0.1:8188",
        "studio.image_workflow": null,
        "studio.video_workflow": null,
        "studio.timeout_sec": 1800,
        "studio.poll_interval_sec": 1,
        "studio.variables": {},
        startup_timeout_sec: 600,
        loop_threshold: 2,
      },
    },
  } as ConfigView,
  engines: [
    { id: "llama-server", title: "llama.cpp", job: "Runs .gguf models on every computer", path: scene === "new" ? null : "/usr/local/bin/llama-server", managed: false, version: "b13865", size: 658e6, can_install: true, note: null },
    { id: "basalt", title: "Basalt", job: "Runs .basalt models, the fastest on this card", path: scene === "new" ? null : "~/.localforge/engines/basalt-v0.12.0/bin/basalt", managed: true, version: "v0.12.0", size: 525e6, can_install: true, note: null },
  ] as EngineInfo[],
  settings: {
    localforgePath: "",
    configPath: "",
    startMinimized: true,
    autoStartServer: true,
    autoLaunchOpencode: false,
    closeToTray: true,
  } as Settings,
  overview: {
    folder: "~/models",
    free_disk: 143e9,
    preset: "16gb-blackwell",
    installed:
      scene === "new"
        ? []
        : [
            { path: "~/models/Devstral-Small-2-24B-Instruct-2512-Q3_K_XL.gguf", file: "Devstral-Small-2-24B-Instruct-2512-Q3_K_XL.gguf", name: "Devstral Small 2 24B", size: 11.9e9, fit: "good", settings: null },
            { path: "~/models/Qwen4-35B-A3B-NVFP4.basalt", file: "Qwen4-35B-A3B-NVFP4.basalt", name: "Qwen4 35B A3B", size: 34.4e9, fit: "slow", settings: null },
          ],
    recommended: [
      { repo: "florian862-art/Muse-Glimmer-1.5-30B-STQ-Basalt", file: "Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt", name: "Muse Glimmer 1.5 30B", size: 14.9e9, memory_gb: 13.5, fit: "good", about: "Strongest coding agent for a 16 GB card. Fits completely on the card." },
      { repo: "ornith-ai/Ornith-1.5-9B-GGUF", file: "Ornith-1.5-9B-Q4_K_M.gguf", name: "Ornith 1.5 9B", size: 5.8e9, memory_gb: 7.5, fit: "good", about: "Small coding agent for a Mac mini with 16 GB or a card with 8 to 12 GB." },
      { repo: "unsloth/Muse-Glimmer-1.5-30B-GGUF", file: "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt", name: "Qwen4 35B A3B", size: 28.5e9, memory_gb: 17, fit: "slow", about: "Strongest coding agent for 24 GB cards and Macs with 32 GB or more." },
    ],
  } as Overview,
  stopped: new Set<string>(),
  connected: scene !== "new",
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
      return ["8gb-universal", "12gb-universal", "16gb-universal", "16gb-blackwell", "24gb-universal", "macbook-neo", "mac-mini", "apple-silicon"].map((name) => {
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
        version: "0.4.0",
        localforgePath: "/usr/local/bin/localforge",
        opencodeApp: "/Applications/OpenCode.app",
        configPath: sample.config.path,
        configExists: true,
        opencodeConfigPath: "~/.config/opencode/opencode.jsonc",
        opencodeConfigExists: sample.connected,
        opencodeConnected: sample.connected,
      } satisfies AppInfo;
    case "engine_list":
      return structuredClone(sample.engines);
    case "install_engines":
      sample.stopped.delete("engines");
      for (let i = 0; i <= 30; i++) {
        send("download", { file: "engines", step: { state: "downloading", done: (i / 30) * 757e6, total: 757e6 } });
        await wait(150);
        if (sample.stopped.has("engines")) return false;
      }
      send("download", { file: "engines", step: { state: "installing", done: 757e6, total: 757e6 } });
      await wait(1200);
      for (const engine of sample.engines) Object.assign(engine, { path: `~/.localforge/engines/${engine.id}`, managed: true });
      return true;
    case "model_overview":
      return structuredClone(sample.overview);
    case "search_models":
      if (String(args["query"]).includes("offline")) throw "Hugging Face could not be reached. Check your internet connection.";
      if (String(args["query"]).includes("zzz")) return [];
      return [
        { repo: "unsloth/Qwen3.5-4B-GGUF", downloads: 3114236, likes: 420 },
        { repo: "a-publisher-with-a-long-name/A-Model-With-A-Very-Long-Name-30B-Instruct-Extra-Edition-GGUF", downloads: 1979, likes: 3 },
      ] satisfies HubRepo[];
    case "model_files":
      return (["Q2_K", "Q4_K_M", "Q8_0"] as const).map((quant, i) => ({
        repo: String(args["repo"]),
        file: `Qwen3.5-4B-${quant}.gguf`,
        name: "Qwen3.5 4B",
        size: (i + 1) * 6e9,
        memory_gb: (i + 1) * 6,
        fit: (["good", "slow", "too-big"] as const)[i] ?? "good",
      })) satisfies HubFile[];
    case "download_model": {
      const file = String(args["file"]);
      sample.stopped.delete(file);
      for (let i = 0; i <= 40; i++) {
        send("download", { file, step: { state: "downloading", done: (i / 40) * 14.9e9, total: 14.9e9 } });
        await wait(150);
        if (sample.stopped.has(file)) return null;
      }
      const path = `~/models/${file}`;
      sample.overview.recommended = sample.overview.recommended.filter((item) => item.file !== file);
      sample.overview.installed.push({ path, file, name: modelName(file), size: 14.9e9, fit: "good", settings: null });
      return path;
    }
    case "cancel_download":
      sample.stopped.add(String(args["file"]));
      return;
    case "sync_opencode":
      if (!args["refresh"]) sample.connected = true;
      return "OpenCode has loaded the new settings.";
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

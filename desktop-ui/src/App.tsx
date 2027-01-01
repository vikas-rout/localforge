import { CircleAlert, CircleCheck, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import DashboardView from "./components/DashboardView";
import GetModelsView from "./components/GetModelsView";
import LogsView from "./components/LogsView";
import ModelsConfigView from "./components/ModelsConfigView";
import SettingsView from "./components/SettingsView";
import Sidebar, { type Tab } from "./components/Sidebar";
import { api, errorText, modelForm, modelName, on, type AppInfo, type ConfigView, type LogLine, type ModelSettings, type Overview, type Role, type Settings, type Telemetry } from "./lib/api";

const MAX_LINES = 500;

export interface Notice {
  kind: "good" | "bad";
  text: string;
}

/** Runs an action and shows its error. Gives true when it worked. */
export type Attempt = (work: () => Promise<unknown>, done?: string) => Promise<boolean>;

/** Makes a model file the planner, the builder or both. */
export type UseModel = (path: string, known: ModelSettings | null, roles: Role[]) => Promise<void>;

function merge(before: LogLine[], fresh: LogLine[]): LogLine[] {
  const last = before.at(-1)?.id ?? 0;
  const added = fresh.filter((line) => line.id > last);
  return added.length ? [...before, ...added].slice(-MAX_LINES) : before;
}

export default function App() {
  const [tab, setTab] = useState<Tab>("home");
  const [telemetry, setTelemetry] = useState<Telemetry | null>(null);
  const [logs, setLogs] = useState<LogLine[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [autostart, setAutostart] = useState(false);
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [unsaved, setUnsaved] = useState(false);
  const [config, setConfig] = useState<ConfigView | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [downloading, setDownloading] = useState<number | null>(null);

  const attempt: Attempt = useCallback(async (work, done) => {
    try {
      await work();
      if (done) setNotice({ kind: "good", text: done });
      return true;
    } catch (error) {
      setNotice({ kind: "bad", text: errorText(error) });
      return false;
    }
  }, []);

  const refreshInfo = useCallback(() => attempt(async () => setInfo(await api.appInfo())), [attempt]);

  const refreshModels = useCallback(() => attempt(async () => setOverview(await api.modelOverview())), [attempt]);
  const loadConfig = useCallback(() => attempt(async () => setConfig(await api.loadConfig())), [attempt]);
  const configPath = settings?.configPath;
  useEffect(() => {
    if (configPath === undefined) return;
    void loadConfig();
    void refreshModels();
  }, [configPath, loadConfig, refreshModels]);

  useEffect(() => {
    // Listen first, then load, so nothing in between is lost.
    const stops = [
      on("telemetry", setTelemetry),
      on("logs", (fresh) => setLogs((before) => merge(before, fresh))),
      on("autostart", setAutostart),
      on("problem", (text) => setNotice({ kind: "bad", text })),
    ];
    void attempt(async () => {
      const [snapshot, saved] = await Promise.all([api.snapshot(), api.getSettings()]);
      setTelemetry(snapshot.telemetry);
      setLogs((newer) => merge(snapshot.logs, newer));
      setSettings(saved.settings);
      setAutostart(saved.autostart);
    });
    void refreshInfo();
    return () => stops.forEach((stop) => stop());
  }, [attempt, refreshInfo]);

  useEffect(() => {
    if (notice?.kind !== "good") return;
    const timer = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(timer);
  }, [notice]);

  const saveSettings = useCallback(
    async (change: Partial<Settings>) => {
      if (!settings) return false;
      const next = { ...settings, ...change };
      const saved = await attempt(() => api.saveSettings(next));
      if (saved) {
        setSettings(next);
        void refreshInfo();
      }
      return saved;
    },
    [attempt, refreshInfo, settings],
  );

  const external = telemetry?.external ?? false;
  /** After every saved change: new names in OpenCode, fresh pages, and the server with the new models. */
  const applyConfig = useCallback(
    async (done: string) => {
      await loadConfig();
      void refreshInfo();
      await attempt(() => api.syncOpencode(true));
      void refreshModels();
      await attempt(async () => {
        if (!external) await api.restartServer();
      }, external ? `${done} Restart LocalForge where it was started to use the change.` : `${done} LocalForge is restarting.`);
    },
    [attempt, external, loadConfig, refreshInfo, refreshModels],
  );

  const applyModel: UseModel = async (path, known, roles) => {
    if (unsaved) {
      setNotice({ kind: "bad", text: "The Models page has changes that are not saved. Save or undo them first." });
      return;
    }
    const saved = await attempt(async () => {
      const { form } = await api.loadConfig();
      const model = modelForm(path, known, overview?.installed ?? []);
      await api.saveConfig({ ...form, models: { ...form.models, ...Object.fromEntries(roles.map((role) => [role, model])) } });
    });
    if (saved) await applyConfig(`${modelName(path)} is now your ${roles.length > 1 ? "planner and builder" : roles[0]}.`);
  };

  const page = (id: Tab) => `min-h-0 flex-1 ${tab === id ? "flex flex-col" : "hidden"}`;

  return (
    <div className="flex h-full">
      <Sidebar tab={tab} state={telemetry?.state ?? "stopped"} unsaved={unsaved} downloading={downloading} onSelect={setTab} />
      <main className="flex min-w-0 flex-1 flex-col">
        {notice && (
          <div role={notice.kind === "bad" ? "alert" : "status"} className="mx-5 mt-4 flex items-start gap-3 rounded-xl border border-line bg-raised py-2 pr-2 pl-3">
            {notice.kind === "good" ? (
              <CircleCheck className="mt-1.5 size-4 shrink-0 text-emerald-400" aria-hidden />
            ) : (
              <CircleAlert className="mt-1.5 size-4 shrink-0 text-rose-400" aria-hidden />
            )}
            <p className="max-h-24 min-w-0 flex-1 overflow-y-auto py-1 break-words">{notice.text}</p>
            <button type="button" className="btn btn-icon h-7 w-7" aria-label="Close message" onClick={() => setNotice(null)}>
              <X />
            </button>
          </div>
        )}
        {/* All pages stay alive, so unsaved changes and a running benchmark survive a change of tab. */}
        <div className={page("home")}>
          <DashboardView telemetry={telemetry} config={config} overview={overview} info={info} attempt={attempt} refreshInfo={refreshInfo} onOpen={setTab} />
        </div>
        <div className={page("models")}>
          <ModelsConfigView
            settings={settings}
            info={info}
            external={external}
            view={config}
            overview={overview}
            reload={loadConfig}
            attempt={attempt}
            saveSettings={saveSettings}
            onUnsaved={setUnsaved}
            onSaved={applyConfig}
            onGetModels={() => setTab("get")}
          />
        </div>
        <div className={page("get")}>
          <GetModelsView
            overview={overview}
            refresh={refreshModels}
            builderPath={config?.form.models.builder?.path ?? ""}
            plannerPath={config?.form.models.planner?.path ?? ""}
            onUse={applyModel}
            onProgress={setDownloading}
          />
        </div>
        <div className={page("logs")}>
          <LogsView logs={logs} active={tab === "logs"} attempt={attempt} onClear={() => setLogs([])} />
        </div>
        <div className={page("settings")}>
          <SettingsView settings={settings} autostart={autostart} info={info} attempt={attempt} saveSettings={saveSettings} refreshInfo={refreshInfo} />
        </div>
      </main>
    </div>
  );
}

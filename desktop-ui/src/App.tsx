import { CircleAlert, CircleCheck, Save, Undo2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import DashboardView from "./components/DashboardView";
import GetModelsView from "./components/GetModelsView";
import LogsView from "./components/LogsView";
import ModelsView from "./components/ModelsView";
import SettingsView from "./components/SettingsView";
import Sidebar, { type Tab } from "./components/Sidebar";
import { api, errorText, modelForm, modelName, on, onlyNamesDiffer, ROLES, type AppInfo, type ConfigForm, type ConfigView, type EngineInfo, type LogLine, type ModelSettings, type Overview, type Settings, type Telemetry } from "./lib/api";
import { ENGINES, useDownloads } from "./lib/downloads";

const MAX_LINES = 500;

export interface Notice {
  kind: "good" | "bad";
  text: string;
}

/** Runs an action and shows its error. Gives true when it worked. */
export type Attempt = (work: () => Promise<unknown>, done?: string) => Promise<boolean>;

/** Makes a model file plan and build, and saves that at once. */
export type UseModel = (path: string, known: ModelSettings | null) => Promise<void>;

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
  const [form, setFormState] = useState<ConfigForm | null>(null);
  const [saving, setSaving] = useState(false);
  const [engines, setEngines] = useState<EngineInfo[] | null>(null);
  const [config, setConfig] = useState<ConfigView | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const downloads = useDownloads();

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
  const refreshEngines = useCallback(() => attempt(async () => setEngines(await api.engineList())), [attempt]);
  const setForm = useCallback((change: (form: ConfigForm) => ConfigForm) => setFormState((before) => before && change(before)), []);
  useEffect(() => setFormState(config?.form ?? null), [config]);
  const unsaved = form !== null && config !== null && JSON.stringify(form) !== JSON.stringify(config.form);
  const configPath = settings?.configPath;
  useEffect(() => {
    if (configPath === undefined) return;
    void loadConfig();
    void refreshModels();
    void refreshEngines();
  }, [configPath, loadConfig, refreshEngines, refreshModels]);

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
  const busy = useRef(false);
  /** Saves the form, tells OpenCode, and starts the server again only if more than a name changed. */
  const save = async (next: ConfigForm, done: string): Promise<boolean> => {
    if (!config || busy.current) return false;
    busy.current = true;
    setSaving(true);
    const restart = !onlyNamesDiffer(next, config.form);
    const saved = await attempt(() => api.saveConfig(next));
    if (saved) {
      await loadConfig();
      let text = done;
      await attempt(async () => {
        text = [done, await api.syncOpencode(true)].filter(Boolean).join(" ");
      });
      void refreshInfo();
      void refreshModels();
      void refreshEngines();
      if (!restart) setNotice({ kind: "good", text });
      else if (external) setNotice({ kind: "good", text: `${text} Restart LocalForge where it was started to use the change.` });
      else {
        setNotice({ kind: "good", text: `${text} LocalForge is starting again.` });
        await attempt(api.restartServer);
      }
    }
    busy.current = false;
    setSaving(false);
    return saved;
  };

  const applyModel: UseModel = async (path, known) => {
    if (!form) return;
    const model = modelForm(path, known, overview?.installed ?? []);
    await save({ ...form, models: Object.fromEntries(ROLES.map((role) => [role, model])) }, `${modelName(path)} is now in use.`);
  };

  const installEngines = async (again: boolean) => {
    if (await downloads.start(ENGINES, () => api.installEngines(again))) {
      await refreshEngines();
      setNotice({ kind: "good", text: "The engines are installed." });
    }
  };
  const connect = async () => {
    let text = "";
    if (await attempt(async () => void (text = await api.syncOpencode()))) {
      setNotice({ kind: "good", text: `OpenCode is connected. ${text}`.trim() });
      await refreshInfo();
    }
  };

  const page = (id: Tab) => `min-h-0 flex-1 ${tab === id ? "flex flex-col" : "hidden"}`;

  return (
    <div className="flex h-full">
      <Sidebar tab={tab} state={telemetry?.state ?? "stopped"} downloading={downloads.percent} onSelect={setTab} />
      <main className="flex min-w-0 flex-1 flex-col">
        {notice && (
          <div className="bar"><div className="mx-auto w-full max-w-4xl px-6 pt-4">
          <div role={notice.kind === "bad" ? "alert" : "status"} className="flex items-start gap-3 rounded-xl border border-line bg-raised py-2 pr-2 pl-3">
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
          </div></div>
        )}
        {/* All pages stay alive, so unsaved changes and a running benchmark survive a change of tab. */}
        <div className={page("home")}>
          <DashboardView
            telemetry={telemetry}
            config={config}
            overview={overview}
            engines={engines}
            info={info}
            downloads={downloads}
            attempt={attempt}
            refreshInfo={refreshInfo}
            installEngines={installEngines}
            connect={connect}
            onOpen={setTab}
          />
        </div>
        <div className={page("models")}>
          <ModelsView form={form} overview={overview} setForm={setForm} attempt={attempt} onUse={applyModel} onGetModels={() => setTab("get")} />
        </div>
        <div className={page("get")}>
          <GetModelsView
            overview={overview}
            downloads={downloads}
            refresh={refreshModels}
            hasModel={ROLES.some((role) => config?.form.models[role]?.path)}
            onUse={applyModel}
            onShowModels={() => setTab("models")}
          />
        </div>
        <div className={page("settings")}>
          <SettingsView
            settings={settings}
            autostart={autostart}
            info={info}
            form={form}
            overview={overview}
            engines={engines}
            downloads={downloads}
            attempt={attempt}
            setForm={setForm}
            saveSettings={saveSettings}
            installEngines={installEngines}
            connect={connect}
          />
        </div>
        <div className={page("help")}>
          <LogsView logs={logs} active={tab === "help"} url={telemetry?.url ?? ""} attempt={attempt} onClear={() => setLogs([])} />
        </div>
        {unsaved && form && config && (
          <footer className="bar border-t border-line bg-card">
            <div className="mx-auto flex w-full max-w-4xl items-center justify-end gap-2 px-6 py-3">
              <p className="mr-auto min-w-0">Your changes are not saved yet.</p>
              <button type="button" className="btn min-w-28" disabled={saving} onClick={() => setFormState(config.form)}>
                <Undo2 />
                Undo
              </button>
              <button type="button" className="btn btn-primary min-w-28" disabled={saving} onClick={() => void save(form, "Saved.")}>
                <Save />
                {saving ? "Saving…" : "Save"}
              </button>
            </div>
          </footer>
        )}
      </main>
    </div>
  );
}

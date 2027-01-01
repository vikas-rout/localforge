import { FolderOpen, Plus, RefreshCw, Save, Trash2, Undo2 } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import type { Attempt } from "../App";
import { api, pickFile, ROLES, type AppInfo, type ConfigForm, type ConfigView, type Engine, type ModelForm, type Preset, type Role, type Settings } from "../lib/api";

const MODEL_FILES = ["gguf", "basalt"];
const CONTEXT = { min: 8192, max: 131072, step: 8192 };
const NEW_MODEL: ModelForm = { engine: "auto", path: "", fallbackPath: "", maxContext: 65536, isMoe: false, temperature: 0.6 };

interface PathFieldProps {
  label: string;
  value: string;
  placeholder?: string;
  extensions?: string[];
  onChange: (value: string) => void;
}

function PathField({ label, value, placeholder, extensions, onChange }: PathFieldProps) {
  const id = useId();
  const browse = async () => {
    const path = await pickFile(`Choose: ${label}`, extensions);
    if (path) onChange(path.replace(/^([A-Za-z]:)?\\.*/, (found) => found.replaceAll("\\", "/")));
  };
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="label">
        {label}
      </label>
      <div className="mt-1.5 flex gap-2">
        <input id={id} className="field font-mono text-xs" spellCheck={false} value={value} title={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
        <button type="button" className="btn" aria-label={`Browse for ${label}`} onClick={() => void browse()}>
          <FolderOpen />
          Browse…
        </button>
      </div>
    </div>
  );
}

interface SliderProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  /** Limits of the number box, where they are wider than the slider. */
  lowest?: number;
  onChange: (value: number) => void;
}

function Slider({ label, value, min, max, step, lowest = min, onChange }: SliderProps) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    const number = Number(draft);
    if (draft?.trim() && Number.isFinite(number)) {
      const limited = Math.min(Math.max(number, lowest), Math.max(max, value));
      onChange(step >= 1 ? Math.round(limited) : Number(limited.toFixed(2)));
    }
    setDraft(null);
  };
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="label">
        {label}
      </label>
      <div className="mt-1.5 flex items-center gap-3">
        <input id={id} type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <input
          className="field w-24 shrink-0 text-right font-mono text-xs tabular-nums"
          inputMode="decimal"
          aria-label={`${label}, exact value`}
          value={draft ?? value}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
        />
      </div>
    </div>
  );
}

function ModelCard({ role, model, onChange, onRemove }: { role: Role; model: ModelForm; onChange: (change: Partial<ModelForm>) => void; onRemove: () => void }) {
  const id = useId();
  return (
    <section className="card grid gap-4 p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="heading capitalize">{role}</h3>
        <button type="button" className="btn btn-icon" aria-label={`Remove ${role}`} title={`Remove ${role}`} onClick={onRemove}>
          <Trash2 />
        </button>
      </div>
      <PathField label="Model file" value={model.path} placeholder="Choose a .gguf or .basalt file" extensions={MODEL_FILES} onChange={(path) => onChange({ path })} />
      <PathField
        label="Fallback file, used when Basalt cannot run"
        value={model.fallbackPath}
        placeholder="Optional .gguf file"
        extensions={["gguf"]}
        onChange={(fallbackPath) => onChange({ fallbackPath })}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="min-w-0">
          <label htmlFor={`${id}-engine`} className="label">
            Engine
          </label>
          <select id={`${id}-engine`} className="field mt-1.5" value={model.engine} onChange={(e) => onChange({ engine: e.target.value as Engine })}>
            <option value="auto">Automatic</option>
            <option value="basalt">Basalt</option>
            <option value="llama-server">llama-server</option>
          </select>
        </div>
        <div className="min-w-0">
          <label htmlFor={`${id}-moe`} className="label">
            Mixture of experts
          </label>
          <div className="mt-1.5 flex h-9 items-center gap-3">
            <input id={`${id}-moe`} type="checkbox" role="switch" className="switch" checked={model.isMoe} onChange={(e) => onChange({ isMoe: e.target.checked })} />
            <span className="text-xs text-soft">{model.isMoe ? "Experts stay in RAM" : "Off"}</span>
          </div>
        </div>
        <Slider label="Maximum context" value={model.maxContext} {...CONTEXT} lowest={1024} onChange={(maxContext) => onChange({ maxContext })} />
        <Slider label="Temperature" value={model.temperature} min={0} max={2} step={0.05} onChange={(temperature) => onChange({ temperature })} />
      </div>
    </section>
  );
}

interface Props {
  settings: Settings | null;
  info: AppInfo | null;
  external: boolean;
  attempt: Attempt;
  saveSettings: (change: Partial<Settings>) => Promise<boolean>;
  onUnsaved: (unsaved: boolean) => void;
  onSaved: () => Promise<unknown>;
}

export default function ModelsConfigView({ settings, info, external, attempt, saveSettings, onUnsaved, onSaved }: Props) {
  const presetId = useId();
  const [view, setView] = useState<ConfigView | null>(null);
  const [form, setForm] = useState<ConfigForm | null>(null);
  const [program, setProgram] = useState("");
  const [presets, setPresets] = useState<Preset[]>([]);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState<"save" | "sync" | null>(null);

  const configPath = settings?.configPath;
  const savedProgram = settings?.localforgePath ?? "";
  const unsaved = form !== null && view !== null && (JSON.stringify(form) !== JSON.stringify(view.form) || program !== savedProgram);

  const load = useCallback(
    () =>
      attempt(async () => {
        const loaded = await api.loadConfig();
        setView(loaded);
        setForm(loaded.form);
      }),
    [attempt],
  );

  useEffect(() => {
    if (configPath !== undefined) void load();
  }, [configPath, load]);
  useEffect(() => setProgram(savedProgram), [savedProgram]);
  useEffect(() => void attempt(async () => setPresets(await api.listPresets())), [attempt]);
  useEffect(() => onUnsaved(unsaved), [onUnsaved, unsaved]);

  const change = (part: Partial<ConfigForm>) => setForm((before) => before && { ...before, ...part });
  const changeModel = (role: Role, part: Partial<ModelForm>) =>
    setForm((before) => before && { ...before, models: { ...before.models, [role]: { ...(before.models[role] ?? NEW_MODEL), ...part } } });
  const removeModel = (role: Role) =>
    setForm((before) => {
      if (!before) return before;
      const models = { ...before.models };
      delete models[role];
      return { ...before, models };
    });

  // Presets hold placeholder file names, so the chosen files stay.
  const applyPreset = () => {
    const preset = presets.find((p) => p.name === chosen);
    if (!preset || !form) return;
    const models: ConfigForm["models"] = {};
    for (const role of ROLES) {
      const values = preset.form.models[role];
      const current = form.models[role];
      if (values) models[role] = { ...values, path: current?.path ?? "", fallbackPath: current?.fallbackPath ?? "" };
    }
    setForm({ ...form, models, minReserveMib: preset.form.minReserveMib });
  };

  const save = async () => {
    if (!form) return;
    setBusy("save");
    const done = external ? "Saved. Restart the server where it was started to use the changes." : "Saved. The server is restarting.";
    const saved = (program === savedProgram || (await saveSettings({ localforgePath: program.trim() }))) && (await attempt(() => api.saveConfig(form)));
    if (saved) {
      await load();
      void onSaved();
      await attempt(async () => {
        if (!external) await api.restartServer();
      }, done);
    }
    setBusy(null);
  };
  const sync = async () => {
    setBusy("sync");
    await attempt(api.syncOpencode, "OpenCode now uses LocalForge. Restart OpenCode to see it.");
    void onSaved();
    setBusy(null);
  };

  if (!form || !view) {
    return (
      <div className="flex flex-col items-start gap-3 p-5">
        <p className="text-soft">The config is not loaded.</p>
        <button type="button" className="btn" onClick={() => void load()}>
          <RefreshCw />
          Load again
        </button>
      </div>
    );
  }

  const missing = ROLES.find((role) => !form.models[role]);
  const description = presets.find((p) => p.name === chosen)?.description;
  return (
    <>
      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto p-5">
        <header>
          <h1 className="text-base font-semibold">Models & Config</h1>
          <p className="mt-1 truncate font-mono text-xs text-soft" title={view.path}>
            {view.path}
            {!view.exists && " (created when you save)"}
          </p>
        </header>

        <section className="card p-4">
          <label htmlFor={presetId} className="heading">
            Hardware preset
          </label>
          <div className="mt-3 flex gap-2">
            <select id={presetId} className="field" value={chosen} onChange={(e) => setChosen(e.target.value)}>
              <option value="">Choose a preset</option>
              {presets.map((p) => (
                <option key={p.name}>{p.name}</option>
              ))}
            </select>
            <button type="button" className="btn" disabled={!chosen} onClick={applyPreset}>
              Apply preset
            </button>
          </div>
          <p className="mt-2 text-xs text-soft">{description ?? "Sets engine, context and memory values. Your model files stay as they are."}</p>
        </section>

        <section className="card grid gap-4 p-4">
          <h2 className="heading">Programs</h2>
          <PathField label="LocalForge" value={program} placeholder={info?.localforgePath ? `Found: ${info.localforgePath}` : "Not found. Choose the localforge program"} onChange={setProgram} />
          <PathField label="Basalt" value={form.basaltBinary} placeholder="basalt" onChange={(basaltBinary) => change({ basaltBinary })} />
          <PathField label="llama-server" value={form.llamaBinary} placeholder="llama-server" onChange={(llamaBinary) => change({ llamaBinary })} />
        </section>

        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="min-w-0">
            <h2 className="heading">Models</h2>
            <p className="mt-1 text-xs text-soft">LocalForge works with two models: a planner and a builder.</p>
          </div>
          <button
            type="button"
            className="btn"
            disabled={!missing}
            title={missing ? undefined : "Both models are already here"}
            onClick={() => missing && changeModel(missing, missing === "planner" ? { temperature: 0.3 } : {})}
          >
            <Plus />
            Add Model
          </button>
        </div>
        {ROLES.map((role) => {
          const model = form.models[role];
          return model && <ModelCard key={role} role={role} model={model} onChange={(part) => changeModel(role, part)} onRemove={() => removeModel(role)} />;
        })}
      </div>

      <footer className="flex flex-wrap items-center gap-2 border-t border-line px-5 py-3">
        <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void save()}>
          <Save />
          {busy === "save" ? "Saving…" : external ? "Save Config" : "Save Config & Restart Server"}
        </button>
        <button type="button" className="btn" disabled={busy !== null} onClick={() => void sync()}>
          <RefreshCw />
          {busy === "sync" ? "Syncing…" : "Sync to OpenCode"}
        </button>
        {unsaved && (
          <button
            type="button"
            className="btn ml-auto"
            disabled={busy !== null}
            onClick={() => {
              setForm(view.form);
              setProgram(savedProgram);
            }}
          >
            <Undo2 />
            Undo
          </button>
        )}
      </footer>
    </>
  );
}

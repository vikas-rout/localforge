import { ChevronDown, Download, FolderOpen, Plus, RefreshCw, Save, Trash2, Undo2 } from "lucide-react";
import { useEffect, useId, useState, type ReactNode } from "react";

import type { Attempt } from "../App";
import {
  api,
  diskSize,
  modelForm,
  modelName,
  pickFile,
  pickFolder,
  ROLES,
  samePath,
  type AppInfo,
  type ConfigForm,
  type ConfigView,
  type Effort,
  type Engine,
  type ModelForm,
  type Overview,
  type Preset,
  type Role,
  type Settings,
} from "../lib/api";
import { FitTag } from "./GetModelsView";

const MODEL_FILES = ["gguf", "basalt"];
const CONTEXT = { min: 8192, max: 131072, step: 8192 };
const NEW_MODEL: ModelForm = { engine: "auto", path: "", fallbackPath: "", maxContext: 65536, isMoe: false, temperature: 0.6, reasoningEffort: "" };
const BROWSE = "browse";

const PRESET_TITLES: Record<string, string> = {
  "8gb-universal": "Graphics card with 8 GB",
  "12gb-universal": "Graphics card with 12 GB",
  "16gb-universal": "Graphics card with 16 GB",
  "16gb-blackwell": "RTX 50 card with 16 GB",
  "24gb-universal": "Graphics card with 24 GB",
  "macbook-neo": "MacBook Neo, or a Mac with 8 GB",
  "mac-mini": "Mac mini, or a Mac with 16 GB",
  "apple-silicon": "Mac with 24 GB or more",
};
const ROLE_TEXT: Record<Role, { title: string; job: string }> = {
  planner: { title: "Planner", job: "Reads your code and writes the plan." },
  builder: { title: "Builder", job: "Writes and tests the code." },
};

const slashes = (path: string) => path.replace(/^([A-Za-z]:)?\\.*/, (found) => found.replaceAll("\\", "/"));

function More({ title, inCard = false, children }: { title: string; inCard?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={inCard ? "-mx-4 -mb-4 border-t border-line" : ""}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className={`flex w-full cursor-pointer items-center justify-between gap-3 px-4 py-3 text-left font-medium transition-colors hover:bg-raised ${open ? "" : "rounded-b-xl"}`}
      >
        {title}
        <ChevronDown className={`size-4 shrink-0 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden />
      </button>
      {open && <div className="grid gap-4 px-4 pt-1 pb-4">{children}</div>}
    </div>
  );
}

interface PathFieldProps {
  label: string;
  value: string;
  placeholder?: string;
  extensions?: string[];
  folder?: boolean;
  onChange: (value: string) => void;
}

function PathField({ label, value, placeholder, extensions, folder, onChange }: PathFieldProps) {
  const id = useId();
  const browse = async () => {
    const path = await (folder ? pickFolder(`Choose: ${label}`) : pickFile(`Choose: ${label}`, extensions));
    if (path) onChange(slashes(path));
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

interface ModelCardProps {
  title: string;
  job: string;
  model: ModelForm;
  overview: Overview | null;
  onChange: (change: Partial<ModelForm>) => void;
  onRemove?: () => void;
}

function ModelCard({ title, job, model, overview, onChange, onRemove }: ModelCardProps) {
  const id = useId();
  const installed = overview?.installed ?? [];
  const current = installed.find((item) => samePath(item.path, model.path));
  const choose = async (value: string) => {
    const picked = value === BROWSE ? await pickFile("Choose a model file", MODEL_FILES) : value;
    if (!picked) return;
    const path = slashes(picked);
    onChange(modelForm(path, installed.find((item) => samePath(item.path, path))?.settings ?? null, installed));
  };
  return (
    <section className="card grid gap-4 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="heading">{title}</h3>
          <p className="mt-0.5 text-xs text-soft">{job}</p>
        </div>
        {onRemove && (
          <button type="button" className="btn btn-icon" aria-label={`Remove the ${title.toLowerCase()}`} title={`Remove the ${title.toLowerCase()}`} onClick={onRemove}>
            <Trash2 />
          </button>
        )}
      </div>
      <div className="min-w-0">
        <label htmlFor={`${id}-model`} className="label">
          Model
        </label>
        <select id={`${id}-model`} className="field mt-1.5" value={current?.path ?? model.path} onChange={(e) => void choose(e.target.value)}>
          {!model.path && <option value="">Choose a model</option>}
          {model.path && !current && <option value={model.path}>{modelName(model.path)}</option>}
          {installed.map((item) => (
            <option key={item.path} value={item.path}>
              {item.name} ({diskSize(item.size)})
            </option>
          ))}
          <option value={BROWSE}>Another file…</option>
        </select>
        {model.path && (
          <p className="mt-2 flex flex-wrap items-center gap-2 text-xs text-soft">
            {current && <FitTag fit={current.fit} />}
            {overview && !current && <span className="text-amber-300">LocalForge did not see this file. Check that it exists.</span>}
            <span className="min-w-0 font-mono break-all">{model.path}</span>
          </p>
        )}
      </div>
      <More title="Fine-tuning" inCard>
        <p className="text-xs text-soft">These are filled in for you when you choose a model.</p>
        <PathField
          label="Spare model, used when Basalt cannot run the first one"
          value={model.fallbackPath}
          placeholder="Optional .gguf file"
          extensions={["gguf"]}
          onChange={(fallbackPath) => onChange({ fallbackPath })}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="min-w-0">
            <label htmlFor={`${id}-effort`} className="label">
              Thinking before each answer
            </label>
            <select id={`${id}-effort`} className="field mt-1.5" value={model.reasoningEffort} onChange={(e) => onChange({ reasoningEffort: e.target.value as Effort })}>
              <option value="">Automatic</option>
              <option value="low">Short, fastest</option>
              <option value="medium">Medium</option>
              <option value="high">Long</option>
              <option value="xhigh">Longest, slowest</option>
            </select>
          </div>
          <div className="min-w-0">
            <label htmlFor={`${id}-engine`} className="label">
              Engine, the program that runs the model
            </label>
            <select id={`${id}-engine`} className="field mt-1.5" value={model.engine} onChange={(e) => onChange({ engine: e.target.value as Engine })}>
              <option value="auto">Automatic</option>
              <option value="basalt">Basalt (.basalt files)</option>
              <option value="llama-server">llama-server (.gguf files)</option>
            </select>
          </div>
          <Slider label="Memory for the conversation, in tokens" value={model.maxContext} {...CONTEXT} lowest={1024} onChange={(maxContext) => onChange({ maxContext })} />
          <Slider label="Creativity (temperature)" value={model.temperature} min={0} max={2} step={0.05} onChange={(temperature) => onChange({ temperature })} />
          <div className="flex min-w-0 items-center justify-between gap-4 sm:col-span-2">
            <label htmlFor={`${id}-moe`} className="min-w-0">
              <span className="block font-medium">Mixture of experts</span>
              <span className="mt-0.5 block text-xs text-soft">For models such as 35B-A3B. Parts that do not fit on the graphics card stay in the computer’s memory.</span>
            </label>
            <input id={`${id}-moe`} type="checkbox" role="switch" className="switch" checked={model.isMoe} onChange={(e) => onChange({ isMoe: e.target.checked })} />
          </div>
        </div>
      </More>
    </section>
  );
}

interface Props {
  settings: Settings | null;
  info: AppInfo | null;
  external: boolean;
  view: ConfigView | null;
  overview: Overview | null;
  reload: () => Promise<unknown>;
  attempt: Attempt;
  saveSettings: (change: Partial<Settings>) => Promise<boolean>;
  onUnsaved: (unsaved: boolean) => void;
  onSaved: (done: string) => Promise<void>;
  onGetModels: () => void;
}

export default function ModelsConfigView({ settings, info, external, view, overview, reload, attempt, saveSettings, onUnsaved, onSaved, onGetModels }: Props) {
  const presetId = useId();
  const [form, setForm] = useState<ConfigForm | null>(null);
  const [program, setProgram] = useState("");
  const [presets, setPresets] = useState<Preset[]>([]);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  // True while the two cards are shown, even if they hold the same model.
  const [split, setSplit] = useState(false);

  const savedProgram = settings?.localforgePath ?? "";
  const unsaved = form !== null && view !== null && (JSON.stringify(form) !== JSON.stringify(view.form) || program !== savedProgram);

  useEffect(() => {
    setForm(view?.form ?? null);
    setSplit(false);
  }, [view]);
  useEffect(() => setProgram(savedProgram), [savedProgram]);
  useEffect(() => void attempt(async () => setPresets(await api.listPresets())), [attempt]);
  useEffect(() => onUnsaved(unsaved), [onUnsaved, unsaved]);

  const change = (part: Partial<ConfigForm>) => setForm((before) => before && { ...before, ...part });
  const changeModel = (role: Role, part: Partial<ModelForm>) =>
    setForm((before) => before && { ...before, models: { ...before.models, [role]: { ...(before.models[role] ?? NEW_MODEL), ...part } } });
  const { planner, builder } = form?.models ?? {};
  const same = !split && planner !== undefined && builder !== undefined && JSON.stringify(planner) === JSON.stringify(builder);
  const changeBoth = (part: Partial<ModelForm>) => ROLES.forEach((role) => changeModel(role, part));
  const shareModel = (share: boolean) => {
    setSplit(!share);
    const model = builder?.path ? builder : planner;
    if (share && model) changeBoth(model);
  };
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
      if (values) models[role] = { ...values, reasoningEffort: current?.reasoningEffort ?? "", path: current?.path ?? "", fallbackPath: current?.fallbackPath ?? "" };
    }
    setSplit(false);
    setForm({ ...form, models, minReserveMib: preset.form.minReserveMib });
  };

  const save = async () => {
    if (!form) return;
    setBusy(true);
    const saved = (program === savedProgram || (await saveSettings({ localforgePath: program.trim() }))) && (await attempt(() => api.saveConfig(form)));
    if (saved) await onSaved("Saved.");
    setBusy(false);
  };

  if (!form || !view) {
    return (
      <div className="flex flex-col items-start gap-3 p-5">
        <p className="text-soft">The settings are not loaded.</p>
        <button type="button" className="btn" onClick={() => void reload()}>
          <RefreshCw />
          Load again
        </button>
      </div>
    );
  }

  const missing = ROLES.filter((role) => !form.models[role]);
  const description = presets.find((p) => p.name === chosen)?.description;
  const recommended = overview?.preset;
  return (
    <>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="page">
          <header className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h1 className="text-base font-semibold">Models</h1>
              <p className="mt-1 text-soft">Choose which AI plans your work and which one writes the code.</p>
            </div>
            <button type="button" className="btn" onClick={onGetModels}>
              <Download />
              Get more models
            </button>
          </header>

          {(builder || planner) && (
            <section className="card flex items-center justify-between gap-6 p-4">
              <label htmlFor={`${presetId}-same`} className="min-w-0">
                <span className="block font-medium">Use one model for everything</span>
                <span className="mt-0.5 block text-xs text-soft">Nothing has to load again between planning and building. Best for most computers.</span>
              </label>
              <input id={`${presetId}-same`} type="checkbox" role="switch" className="switch" checked={same} onChange={(e) => shareModel(e.target.checked)} />
            </section>
          )}

          {same && builder ? (
            <ModelCard title="Planner and builder" job="Plans, writes and tests the code." model={builder} overview={overview} onChange={changeBoth} />
          ) : (
            ROLES.map((role) => {
              const model = form.models[role];
              return (
                model && (
                  <ModelCard key={role} {...ROLE_TEXT[role]} model={model} overview={overview} onChange={(part) => changeModel(role, part)} onRemove={() => removeModel(role)} />
                )
              );
            })
          )}
          {missing.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {missing.map((role) => (
                <button key={role} type="button" className="btn" onClick={() => changeModel(role, role === "planner" ? { temperature: 0.3 } : {})}>
                  <Plus />
                  Add a {role}
                </button>
              ))}
            </div>
          )}

          <section className="card p-4">
            <label htmlFor={presetId} className="heading">
              Settings for your computer
            </label>
            <div className="mt-3 flex gap-2">
              <select id={presetId} className="field" value={chosen} onChange={(e) => setChosen(e.target.value)}>
                <option value="">Choose your computer</option>
                {presets.map((p) => (
                  <option key={p.name} value={p.name}>
                    {PRESET_TITLES[p.name] ?? p.name}
                    {p.name === recommended ? " (this computer)" : ""}
                  </option>
                ))}
              </select>
              <button type="button" className="btn" disabled={!chosen} onClick={applyPreset}>
                Use these
              </button>
            </div>
            <p className="mt-2 text-xs text-soft">{description ?? "Fills in the fine-tuning for a type of computer. Your models stay as they are."}</p>
          </section>

          <section className="card overflow-hidden">
              <More title="Programs and folders">
                <PathField
                  label="Folder for downloaded models"
                  value={form.modelsDir}
                  placeholder={overview ? overview.folder : "Automatic"}
                  folder
                  onChange={(modelsDir) => change({ modelsDir })}
                />
                <PathField label="LocalForge program" value={program} placeholder={info?.localforgePath ? `Found: ${info.localforgePath}` : "Not found. Choose the localforge program"} onChange={setProgram} />
                <PathField label="Basalt program, for .basalt models" value={form.basaltBinary} placeholder="basalt" onChange={(basaltBinary) => change({ basaltBinary })} />
                <PathField label="llama-server program, for .gguf models" value={form.llamaBinary} placeholder="llama-server" onChange={(llamaBinary) => change({ llamaBinary })} />
                <p className="text-xs break-all text-soft">
                  All of this is saved in <span className="font-mono">{view.path}</span>
                  {!view.exists && " (created when you save)"}
                </p>
              </More>
          </section>
        </div>
      </div>

      <footer className="flex flex-wrap items-center gap-2 border-t border-line px-5 py-3">
        <button type="button" className="btn btn-primary" disabled={busy || !unsaved} onClick={() => void save()}>
          <Save />
          {busy ? "Saving…" : external ? "Save" : "Save and restart"}
        </button>
        {unsaved ? (
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => {
              setForm(view.form);
              setSplit(false);
              setProgram(savedProgram);
            }}
          >
            <Undo2 />
            Undo
          </button>
        ) : (
          <p className="text-xs text-soft">No changes to save.</p>
        )}
      </footer>
    </>
  );
}

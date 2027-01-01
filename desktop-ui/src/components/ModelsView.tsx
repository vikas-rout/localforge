import { Download, Plus } from "lucide-react";
import { useEffect, useState } from "react";

import type { Attempt, UseModel } from "../App";
import { api, diskSize, modelForm, modelName, pickFile, ROLES, samePath, titleFor, type ConfigForm, type Effort, type Engine, type LocalModel, type ModelForm, type Overview, type Preset, type Role } from "../lib/api";
import { FitTag } from "./FitTag";
import { Drawer, LinesRow, NumberRow, Page, PathRow, Row, Section, SelectRow, SwitchRow, TextRow } from "./ui";

const BROWSE = "browse";
const PRESET_TITLES: Record<string, string> = {
  "8gb-universal": "Graphics card with 8 GB",
  "12gb-universal": "Graphics card with 12 GB",
  "16gb-universal": "Graphics card with 16 GB",
  "16gb-blackwell": "RTX 50 card with 16 GB",
  "24gb-universal": "Graphics card with 24 GB",
  "macbook-neo": "MacBook Neo, Mac with 8 GB",
  "mac-mini": "Mac mini, Mac with 16 GB",
  "apple-silicon": "Mac with 24 GB or more",
};
const ROLE_TEXT: Record<Role, { title: string; job: string }> = {
  planner: { title: "Planner", job: "Reads your code and writes the plan" },
  builder: { title: "Builder", job: "Writes and tests the code" },
};
const slashes = (path: string) => path.replace(/^([A-Za-z]:)?\\.*/, (found) => found.replaceAll("\\", "/"));

interface PickProps {
  title: string;
  job: string;
  path: string;
  overview: Overview | null;
  onPick: (path: string, known: LocalModel | undefined) => void;
}

function PickRow({ title, job, path, overview, onPick }: PickProps) {
  const installed = overview?.installed ?? [];
  const current = installed.find((item) => samePath(item.path, path));
  const choose = async (value: string) => {
    const picked = value === BROWSE ? await pickFile("Choose a model file", ["gguf", "basalt"]) : value;
    if (picked) onPick(slashes(picked), installed.find((item) => samePath(item.path, slashes(picked))));
  };
  return (
    <SelectRow
      title={title}
      hint={path && overview && !current ? <span className="text-amber-300">This model file was not found. Choose another one.</span> : job}
      value={current?.path ?? path}
      onChange={(value) => void choose(value)}
      options={[
        ...(path ? [] : ([["", "Choose a model"]] as [string, string][])),
        ...(path && !current ? ([[path, modelName(path)]] as [string, string][]) : []),
        ...installed.map((item): [string, string] => [item.path, `${item.name} (${diskSize(item.size)})`]),
        [BROWSE, "Another file…"],
      ]}
    />
  );
}

function Tuning({ title, model, onChange }: { title: string; model: ModelForm; onChange: (part: Partial<ModelForm>) => void }) {
  return (
    <Drawer title={title} hint="Filled in for you when you choose a model. Change it only if you want to.">
      <SelectRow
        title="Thinking before each answer"
        hint="Longer thinking solves harder tasks, and takes more time."
        value={model.reasoningEffort}
        onChange={(value) => onChange({ reasoningEffort: value as Effort })}
        options={[["", "Automatic"], ["low", "Short, fastest"], ["medium", "Medium"], ["high", "Long"], ["xhigh", "Longest, slowest"]]}
      />
      <NumberRow title="Most thinking in one answer" hint="Stops a model that thinks for too long." value={model.thinkingBudget || null} min={256} max={131072} unit="tokens" empty="No limit" onChange={(value) => onChange({ thinkingBudget: value ?? 0 })} />
      <NumberRow title="Conversation memory" hint="How much text and code it can keep in mind, in tokens." value={model.maxContext} min={1024} max={1048576} step={1024} slider={{ min: 8192, max: 131072 }} onChange={(value) => onChange({ maxContext: value ?? 65536 })} />
      <NumberRow title="Creativity" hint="Temperature. Low is predictable, high is varied." value={model.temperature} min={0} max={2} step={0.05} slider={{ min: 0, max: 2 }} onChange={(value) => onChange({ temperature: value ?? 0.6 })} />
      <SwitchRow title="Mixture of experts" hint="For models such as 35B-A3B. Parts that do not fit on the graphics card stay in the computer’s memory." checked={model.isMoe} onChange={(isMoe) => onChange({ isMoe })} />
      <SelectRow
        title="Engine"
        hint="The program that runs the model."
        value={model.engine}
        onChange={(value) => onChange({ engine: value as Engine })}
        options={[["auto", "Automatic"], ["basalt", "Basalt (.basalt files)"], ["llama-server", "llama.cpp (.gguf files)"]]}
      />
      <PathRow title="Spare model" hint="Used when Basalt cannot run the first one." value={model.fallbackPath} placeholder="None" extensions={["gguf"]} onChange={(fallbackPath) => onChange({ fallbackPath })} />
      <PathRow title="Picture file" hint="The mmproj file of a model that can look at pictures." value={model.mmproj} placeholder="None" extensions={["gguf"]} onChange={(mmproj) => onChange({ mmproj })} />
      <LinesRow title="Extra engine options" hint="One on each line, given to the engine as they are." value={model.extraArgs} placeholder="None" onChange={(extraArgs) => onChange({ extraArgs })} />
    </Drawer>
  );
}

interface Props {
  form: ConfigForm | null;
  overview: Overview | null;
  setForm: (change: (form: ConfigForm) => ConfigForm) => void;
  attempt: Attempt;
  onUse: UseModel;
  onGetModels: () => void;
}

export default function ModelsView({ form, overview, setForm, attempt, onUse, onGetModels }: Props) {
  const [presets, setPresets] = useState<Preset[]>([]);
  // True while both choices are shown, even if they hold the same model.
  const [split, setSplit] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => void attempt(async () => setPresets(await api.listPresets())), [attempt]);

  if (!form) return <Page title="My models" text="Reading your settings…">{null}</Page>;

  const { planner, builder } = form.models;
  const plain = (model: ModelForm | undefined) => JSON.stringify({ ...model, name: "" });
  const same = !split && (!planner || !builder || plain(planner) === plain(builder));
  const main = builder?.path ? builder : (planner ?? builder);
  const change = (roles: readonly Role[], part: (role: Role) => Partial<ModelForm>) =>
    setForm((before) => ({ ...before, models: { ...before.models, ...Object.fromEntries(roles.map((role) => [role, { ...modelForm("", null, []), ...before.models[role], ...part(role)}])) } }));
  const pick = (roles: readonly Role[]) => (path: string, known: LocalModel | undefined) => change(roles, () => modelForm(path, known?.settings ?? null, overview?.installed ?? []));
  const share = (one: boolean) => {
    setSplit(!one);
    if (one && main) change(ROLES, (role) => ({ ...main, name: form.models[role]?.name ?? "" }));
  };
  // Presets hold placeholder file names, so the chosen files and names stay.
  const applyPreset = (name: string) => {
    const preset = presets.find((p) => p.name === name);
    if (!preset) return;
    change(ROLES.filter((role) => form.models[role]), (role) => {
      const values = preset.form.models[role] ?? preset.form.models.builder;
      return values ? { maxContext: values.maxContext, temperature: values.temperature } : {};
    });
    setForm((before) => ({ ...before, minReserveMib: preset.form.minReserveMib }));
  };
  const use = async (model: LocalModel) => {
    setBusy(true);
    await onUse(model.path, model.settings);
    setBusy(false);
  };
  const jobs = (path: string) => ROLES.filter((role) => samePath(form.models[role]?.path ?? "", path));
  const auto = (role: Role) => titleFor({ ...form.models, [role]: form.models[role] && { ...form.models[role], name: "" } }, role);

  return (
    <Page title="My models" text="Choose the AI that does the work, and how it is called in OpenCode.">
      <Section title="In use">
        <SwitchRow title="One model for everything" hint="It stays loaded between planning and building. Best for most computers." checked={same} onChange={share} />
        {same ? (
          <PickRow title="Model" job="Plans, writes and tests the code" path={main?.path ?? ""} overview={overview} onPick={pick(ROLES)} />
        ) : (
          ROLES.map((role) => <PickRow key={role} {...ROLE_TEXT[role]} path={form.models[role]?.path ?? ""} overview={overview} onPick={pick([role])} />)
        )}
      </Section>

      {main?.path && (
        <Section title="Names in OpenCode" hint="OpenCode lists two entries: one to plan with, one to build with. Leave a box empty for the automatic name.">
          {ROLES.map((role) => form.models[role] && <TextRow key={role} title={`${ROLE_TEXT[role].title} name`} value={form.models[role]?.name ?? ""} placeholder={auto(role)} onChange={(name) => change([role], () => ({ name }))} />)}
        </Section>
      )}

      <Section title="On this computer" hint={overview ? `Saved in ${overview.folder}. ${diskSize(overview.free_disk)} free.` : "Looking for models…"}>
        {overview?.installed.map((model) => {
          const active = jobs(model.path);
          return (
            <Row
              key={model.path}
              title={
                <>
                  {model.name}
                  <FitTag fit={model.fit} />
                </>
              }
              hint={`${model.file}, ${diskSize(model.size)}`}
            >
              {active.length === 2 || (active.length && !same) ? (
                <span className="tag-slot">
                  <span className="tag tag-good">{active.length === 2 ? "In use" : active[0] === "planner" ? "Plans" : "Builds"}</span>
                </span>
              ) : (
                <button type="button" className="btn" disabled={busy} title="Makes it plan and build" onClick={() => void use(model)}>
                  Use this
                </button>
              )}
            </Row>
          );
        })}
        <Row title={overview?.installed.length ? "Want another one?" : "No models yet"} hint="See what suits this computer, or search Hugging Face.">
          <button type="button" className={`btn ${overview && !overview.installed.length ? "btn-primary" : ""}`} onClick={onGetModels}>
            {overview?.installed.length ? <Plus /> : <Download />}
            Get models
          </button>
        </Row>
      </Section>

      {main?.path && (
        <div className="grid gap-3">
          {same ? <Tuning title="Fine-tuning" model={main} onChange={(part) => change(ROLES, () => part)} /> : ROLES.map((role) => form.models[role] && <Tuning key={role} title={`Fine-tuning: ${role}`} model={form.models[role]} onChange={(part) => change([role], () => part)} />)}
          <section className="card overflow-hidden">
            <SelectRow
              title="Fill in for a type of computer"
              hint="Sets conversation memory, creativity and free memory. Your models stay."
              value=""
              onChange={applyPreset}
              options={[["", "Choose your computer"], ...presets.map((p): [string, string] => [p.name, `${PRESET_TITLES[p.name] ?? p.name}${p.name === overview?.preset ? " (this one)" : ""}`])]}
            />
          </section>
        </div>
      )}
    </Page>
  );
}

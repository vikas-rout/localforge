import { Download, FileCog, FolderOpen, FolderSearch, Link, RefreshCw, Undo2 } from "lucide-react";
import { useState } from "react";

import type { Attempt } from "../App";
import { api, diskSize, pickFile, type AppInfo, type ConfigForm, type EngineInfo, type Overview, type Settings } from "../lib/api";
import { ENGINES, type Downloads } from "../lib/downloads";
import { Drawer, LinesRow, NumberRow, Page, PathRow, Progress, Row, Section, SelectRow, StopButton, SwitchRow, TextRow } from "./ui";

interface Props {
  settings: Settings | null;
  autostart: boolean;
  info: AppInfo | null;
  form: ConfigForm | null;
  overview: Overview | null;
  engines: EngineInfo[] | null;
  downloads: Downloads;
  attempt: Attempt;
  setForm: (change: (form: ConfigForm) => ConfigForm) => void;
  saveSettings: (change: Partial<Settings>) => Promise<boolean>;
  installEngines: (again: boolean) => Promise<void>;
  connect: () => Promise<void>;
}

const text = (value: unknown) => (typeof value === "string" ? value : "");
const number = (value: unknown) => (typeof value === "number" ? value : null);

export default function SettingsView({ settings, autostart, info, form, overview, engines, downloads, attempt, setForm, saveSettings, installEngines, connect }: Props) {
  const [busy, setBusy] = useState(false);
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    await work();
    setBusy(false);
  };
  const app = (title: string, hint: string, key: "startMinimized" | "autoStartServer" | "autoLaunchOpencode" | "closeToTray", enabled = true) => (
    <SwitchRow title={title} hint={hint} checked={settings?.[key] ?? false} disabled={!settings || busy || !enabled} onChange={(on) => void run(() => saveSettings({ [key]: on }))} />
  );
  const choose = async (key: "configPath" | "localforgePath", title: string, extensions?: string[]) => {
    const path = await pickFile(title, extensions);
    if (path) await run(() => saveSettings({ [key]: path }));
  };
  const change = (part: Partial<ConfigForm>) => setForm((before) => ({ ...before, ...part }));
  const advanced = form?.advanced ?? {};
  const set = (key: string) => (value: unknown) => setForm((before) => ({ ...before, advanced: { ...before.advanced, [key]: value } }));
  const lines = (key: string) => (Array.isArray(advanced[key]) ? (advanced[key] as string[]) : []);
  const host = text(advanced["server.host"]);
  const variables = Object.entries((advanced["studio.variables"] ?? {}) as Record<string, string | number>).map(([name, value]) => `${name}=${value}`);
  const job = downloads.jobs[ENGINES];
  const missing = engines?.some((engine) => !engine.path) ?? false;

  return (
    <Page title="Settings" text="Everything can be set here. You never have to edit a file.">
      <Section title="This app" hint="These switches work at once.">
        <SwitchRow title="Open when I sign in" hint="LocalForge is ready as soon as the computer is." checked={autostart} disabled={busy} onChange={(on) => void run(() => attempt(() => api.setAutostart(on)))} />
        {app("Open it without a window", autostart ? "Find it beside the clock." : "Turn on the switch above to use this.", "startMinimized", autostart)}
        {app("Start the models when the app opens", "You do not have to press Start.", "autoStartServer")}
        {app("Open OpenCode when LocalForge is ready", "Happens once each time this app opens.", "autoLaunchOpencode")}
        {app("Keep running when the window closes", settings?.closeToTray === false ? "Off: LocalForge stops, and OpenCode loses its models." : "LocalForge stays beside the clock.", "closeToTray")}
      </Section>

      <Section title="OpenCode" hint="The app where you type what you want.">
        <Row title={info?.opencodeConnected ? "Connected" : "Not connected"} hint={info?.opencodeConnected ? "Changes here reach OpenCode at once, also while it is open." : "Adds your models to OpenCode. Your own OpenCode settings stay."}>
          <button type="button" className={`btn ${info && !info.opencodeConnected ? "btn-primary" : ""}`} disabled={busy} onClick={() => void run(connect)}>
            {info?.opencodeConnected ? <RefreshCw /> : <Link />}
            {info?.opencodeConnected ? "Connect again" : "Connect"}
          </button>
        </Row>
      </Section>

      <Section title="Engines" hint="The programs that run the models. LocalForge installs the ones that suit this computer.">
        {engines === null && <p className="px-4 py-3.5 text-soft">Looking for the engines…</p>}
        {engines?.map((engine) => (
          <Row key={engine.id} title={engine.title} hint={engine.path ? `${engine.job}. ${engine.path}` : `${engine.job}. Not installed.`}>
            <span className="tag-slot">
              <span className={`tag ${engine.path ? "tag-good" : "tag-warn"}`}>{engine.path ? "Installed" : "Missing"}</span>
            </span>
          </Row>
        ))}
        {[...new Set(engines?.map((engine) => engine.note))].map((note) => note && <Row key={note} title={<span className="text-amber-300">{note}</span>} />)}
        {engines && (
          <Row
            title={missing ? "Install what is missing" : "Something wrong with an engine?"}
            hint={missing ? "Downloaded from the makers’ pages on GitHub and checked." : `Downloads both again, up to ${diskSize(engines.reduce((sum, engine) => sum + engine.size, 0))}. LocalForge stops for a moment.`}
            below={job && <Progress job={job} label="Installing the engines" />}
          >
            {job?.state === "running" ? (
              <StopButton onClick={() => downloads.stop(ENGINES)} />
            ) : (
              <button type="button" className={`btn ${missing ? "btn-primary" : ""}`} onClick={() => void installEngines(!missing)}>
                <Download />
                {missing ? "Install" : "Install again"}
              </button>
            )}
          </Row>
        )}
      </Section>

      {form && (
        <>
          <Section title="Folders and memory">
            <PathRow title="Folder for models" hint="Where downloads are saved." value={form.modelsDir} placeholder={overview?.folder ?? "Automatic"} folder onChange={(modelsDir) => change({ modelsDir })} />
            <NumberRow title="Graphics memory to keep free" hint="For the screen and other programs. More is safer, less gives the model more room." value={form.minReserveMib} min={0} max={65536} step={64} unit="MB" onChange={(value) => change({ minReserveMib: value ?? 1024 })} />
          </Section>

          <div className="grid gap-3">
            <Drawer title="Network" hint="Ports, and use from other computers.">
              <SelectRow
                title="Who can use the models"
                hint={host === "127.0.0.1" ? "Only programs on this computer." : <span className="text-amber-300">There is no password. Everyone in your network can use the models.</span>}
                value={host}
                onChange={set("server.host")}
                options={[["127.0.0.1", "Only this computer"], ["0.0.0.0", "All devices in my network"], ...(["127.0.0.1", "0.0.0.0"].includes(host) ? [] : ([[host, host]] as [string, string][]))]}
              />
              <NumberRow title="LocalForge port" hint="OpenCode is told about a change by itself." value={number(advanced["server.port"])} min={1} max={65535} onChange={set("server.port")} />
              <NumberRow title="Basalt port" value={number(advanced["basalt.port"])} min={1} max={65535} onChange={set("basalt.port")} />
              <NumberRow title="llama.cpp port" value={number(advanced["llama_server.port"])} min={1} max={65535} onChange={set("llama_server.port")} />
            </Drawer>
            <Drawer title="Pictures and videos" hint="Lets the AI make images with ComfyUI, if you have it.">
              <TextRow title="ComfyUI address" value={text(advanced["studio.comfyui_url"])} placeholder="http://127.0.0.1:8188" onChange={set("studio.comfyui_url")} />
              <PathRow title="Image workflow" hint="A workflow file saved with “Export (API)”." value={text(advanced["studio.image_workflow"])} placeholder="Built-in example" extensions={["json"]} onChange={set("studio.image_workflow")} />
              <PathRow title="Video workflow" value={text(advanced["studio.video_workflow"])} placeholder="Built-in example" extensions={["json"]} onChange={set("studio.video_workflow")} />
              <LinesRow
                title="Values for the workflows"
                hint="One on each line, for %NAME% in the files."
                value={variables}
                placeholder="CHECKPOINT=model.safetensors"
                onChange={(rows) => set("studio.variables")(Object.fromEntries(rows.filter((row) => row.indexOf("=") > 0).map((row) => [row.slice(0, row.indexOf("=")).trim(), row.slice(row.indexOf("=") + 1).trim()])))}
              />
              <NumberRow title="Longest wait for a result" value={number(advanced["studio.timeout_sec"])} min={1} max={86400} unit="sec" onChange={set("studio.timeout_sec")} />
              <NumberRow title="Look for a result every" value={number(advanced["studio.poll_interval_sec"])} min={0.1} max={60} step={0.1} unit="sec" onChange={set("studio.poll_interval_sec")} />
            </Drawer>
            <Drawer title="For experts" hint="Own programs, files and limits.">
              <PathRow title="Basalt program" hint="Leave it as “basalt” to find it by itself." value={form.basaltBinary} placeholder="basalt" onChange={(basaltBinary) => change({ basaltBinary })} />
              <PathRow title="llama.cpp program" hint="Leave it as “llama-server” to find it by itself." value={form.llamaBinary} placeholder="llama-server" onChange={(llamaBinary) => change({ llamaBinary })} />
              <LinesRow title="Options for llama.cpp" hint="One on each line, used for every model." value={lines("llama_server.extra_args")} placeholder="None" onChange={set("llama_server.extra_args")} />
              <NumberRow title="Size of the graphics memory" hint="Only if LocalForge cannot read it from your card." value={number(advanced["hardware.vram_total_mib"])} min={1} max={16777216} unit="MB" empty="Automatic" onChange={set("hardware.vram_total_mib")} />
              <NumberRow title="Longest wait while a model loads" value={number(advanced["startup_timeout_sec"])} min={1} max={86400} unit="sec" onChange={set("startup_timeout_sec")} />
              <NumberRow title="Stop a repeating model after" hint="The same failed step this many times in a row." value={number(advanced["loop_threshold"])} min={2} max={100} unit="times" onChange={set("loop_threshold")} />
              <Row title="LocalForge program" hint={info?.localforgePath ?? "Not found"}>
                <button type="button" className="btn" disabled={busy || !settings?.localforgePath} onClick={() => void run(() => saveSettings({ localforgePath: "" }))}>
                  <Undo2 />
                  Automatic
                </button>
                <button type="button" className="btn" disabled={busy} onClick={() => void choose("localforgePath", "Choose the LocalForge program")}>
                  <FolderSearch />
                  Choose…
                </button>
              </Row>
              <Row title="LocalForge settings file" hint={info?.configPath}>
                <button type="button" className="btn" disabled={!info?.configExists} onClick={() => void attempt(() => api.reveal("config"))}>
                  <FolderOpen />
                  Show
                </button>
                <button type="button" className="btn" disabled={busy} onClick={() => void choose("configPath", "Choose localforge.yaml", ["yaml", "yml"])}>
                  <FileCog />
                  Use another…
                </button>
              </Row>
              {settings?.configPath && (
                <Row title="You chose this settings file yourself" hint="Go back to the usual one.">
                  <button type="button" className="btn" disabled={busy} onClick={() => void run(() => saveSettings({ configPath: "" }))}>
                    <Undo2 />
                    Automatic
                  </button>
                </Row>
              )}
              <Row title="OpenCode settings file" hint={info?.opencodeConfigPath}>
                <button type="button" className="btn" disabled={!info?.opencodeConfigExists} onClick={() => void attempt(() => api.reveal("opencode"))}>
                  <FolderOpen />
                  Show
                </button>
              </Row>
            </Drawer>
          </div>
        </>
      )}
      <p className="hint">LocalForge Desktop {info?.version}</p>
    </Page>
  );
}

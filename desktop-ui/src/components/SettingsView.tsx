import { FolderOpen, FolderSearch, RefreshCw, Undo2 } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import type { Attempt } from "../App";
import { api, pickFile, type AppInfo, type Settings } from "../lib/api";

function Row({ title, hint, children }: { title: string; hint: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="flex items-center justify-between gap-6 border-b border-line px-4 py-3.5 last:border-0">
      <label htmlFor={id} className="min-w-0">
        <span className="block font-medium">{title}</span>
        <span className="mt-0.5 block text-xs text-soft">{hint}</span>
      </label>
      {children(id)}
    </div>
  );
}

function FileRow({ title, path, exists, children }: { title: string; path: string; exists: boolean; children: ReactNode }) {
  return (
    <div className="border-b border-line px-4 py-3.5 last:border-0">
      <p className="font-medium">{title}</p>
      <p className="mt-0.5 font-mono text-xs break-all text-soft select-text">{path}</p>
      {!exists && <p className="mt-0.5 text-xs text-amber-300">This file does not exist yet.</p>}
      <div className="mt-3 flex flex-wrap gap-2">{children}</div>
    </div>
  );
}

interface Props {
  settings: Settings | null;
  autostart: boolean;
  info: AppInfo | null;
  attempt: Attempt;
  saveSettings: (change: Partial<Settings>) => Promise<boolean>;
  refreshInfo: () => Promise<unknown>;
}

export default function SettingsView({ settings, autostart, info, attempt, saveSettings, refreshInfo }: Props) {
  const [busy, setBusy] = useState(false);
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    await work();
    setBusy(false);
  };
  const toggle = (key: "startMinimized" | "autoStartServer" | "autoLaunchOpencode", enabled = true) =>
    function Switch(id: string) {
      return (
        <input
          id={id}
          type="checkbox"
          role="switch"
          className="switch"
          disabled={!settings || busy || !enabled}
          checked={settings?.[key] ?? false}
          onChange={(e) => void run(() => saveSettings({ [key]: e.target.checked }))}
        />
      );
    };
  const chooseConfig = async () => {
    const path = await pickFile("Choose localforge.yaml", ["yaml", "yml"]);
    if (path) await run(() => saveSettings({ configPath: path }));
  };

  return (
    <div className="overflow-y-auto">
    <div className="page">
      <h1 className="text-base font-semibold">Settings</h1>
      <section className="card">
        <Row title="Open LocalForge when I sign in" hint="It is ready as soon as the computer is.">
          {(id) => (
            <input
              id={id}
              type="checkbox"
              role="switch"
              className="switch"
              disabled={busy}
              checked={autostart}
              onChange={(e) => void run(() => attempt(() => api.setAutostart(e.target.checked)))}
            />
          )}
        </Row>
        <Row title="Open it without a window" hint={autostart ? "Find it beside the clock." : "Turn on the switch above to use this."}>
          {toggle("startMinimized", autostart)}
        </Row>
        <Row title="Start the models when the app opens" hint="You do not have to press Start LocalForge.">
          {toggle("autoStartServer")}
        </Row>
        <Row title="Open OpenCode when LocalForge is ready" hint="Happens once each time this app opens.">
          {toggle("autoLaunchOpencode")}
        </Row>
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-4 py-3.5">
          <div className="min-w-0">
            <p className="font-medium">When the window closes</p>
            <p className="mt-0.5 text-xs text-soft">{settings?.closeToTray === false ? "LocalForge stops, and OpenCode loses its models." : "LocalForge keeps running beside the clock."}</p>
          </div>
          <div className="segments" role="group" aria-label="When the window closes">
            {([true, false] as const).map((value) => (
              <button
                key={String(value)}
                type="button"
                disabled={!settings || busy}
                aria-pressed={settings?.closeToTray === value}
                onClick={() => void run(() => saveSettings({ closeToTray: value }))}
              >
                {value ? "Keep running" : "Stop"}
              </button>
            ))}
          </div>
        </div>
      </section>

      <h2 className="heading">Files</h2>
      <section className="card">
        <FileRow title="LocalForge settings" path={info?.configPath ?? "…"} exists={info?.configExists ?? true}>
          <button type="button" className="btn" disabled={!info?.configExists} onClick={() => void attempt(() => api.reveal("config"))}>
            <FolderOpen />
            Show in folder
          </button>
          <button type="button" className="btn" disabled={busy} onClick={() => void chooseConfig()}>
            <FolderSearch />
            Use another file…
          </button>
          {settings?.configPath && (
            <button type="button" className="btn" disabled={busy} onClick={() => void run(() => saveSettings({ configPath: "" }))}>
              <Undo2 />
              Find automatically
            </button>
          )}
        </FileRow>
        <FileRow title="OpenCode settings" path={info?.opencodeConfigPath ?? "…"} exists={info?.opencodeConfigExists ?? true}>
          <button type="button" className="btn" disabled={!info?.opencodeConfigExists} onClick={() => void attempt(() => api.reveal("opencode"))}>
            <FolderOpen />
            Show in folder
          </button>
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => void run(async () => void ((await attempt(() => api.syncOpencode(), "OpenCode is connected. Close OpenCode and open it again to see the models.")) && (await refreshInfo())))}
          >
            <RefreshCw />
            {info?.opencodeConnected ? "Connect again" : "Connect OpenCode"}
          </button>
        </FileRow>
      </section>
      <p className="text-xs text-soft">LocalForge Desktop {info?.version}</p>
    </div>
    </div>
  );
}

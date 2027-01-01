import { Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api, copyText, errorText, gigabytes, type DoctorReport } from "../lib/api";

const capital = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);

function doctorRows(report: DoctorReport, url: string): [string, string, boolean][] {
  const hw = report.hardware;
  const memory = hw.total_mib
    ? `${gigabytes(hw.total_mib)} total, ${gigabytes(hw.free_mib)} free`
    : hw.gpu_available
      ? "Unknown. Enter it in Settings, under For experts"
      : `No GPU memory, ${gigabytes(hw.ram_mib)} RAM`;
  return [
    ["LocalForge", report.version, true],
    ["Device", hw.name, true],
    ["Memory", memory, hw.total_mib > 0 || !hw.gpu_available],
    ["Basalt models", hw.is_blackwell ? "This card can run them" : "Need an RTX 50 card (optional)", true],
    ["Best preset", report.recommended_preset, true],
    ["Config file", report.config ?? "None. Using the defaults", report.config !== null],
    ["llama.cpp", report.llama_server ?? "Not found", report.llama_server !== null],
    ["Basalt", report.basalt ?? "Not found (optional)", true],
    ["ComfyUI", report.comfyui ? "Running" : "Not running (optional)", true],
    ["Server", report.router ? "Running" : "Not running", report.router],
    ["Address for other apps", `${url}/v1`, true],
    ...Object.entries(report.models).map(([role, model]): [string, string, boolean] => [
      `${capital(role)} model`,
      !model.path
        ? "Not set"
        : model.exists
          ? `Found. Context up to ${model.max_context.toLocaleString("en-US")} (${model.tier} tier)`
          : `File not found: ${model.path}`,
      model.exists,
    ]),
  ];
}

export default function Doctor({ url, onClose }: { url: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let current = true;
    dialog.current?.showModal();
    api.runDoctor().then(
      (value) => current && setReport(value),
      (error: unknown) => current && setProblem(errorText(error)),
    );
    return () => {
      current = false;
    };
  }, []);

  const rows = report ? doctorRows(report, url) : [];
  const copy = () =>
    copyText(rows.map(([name, value]) => `${name}: ${value}`).join("\n")).then(
      () => setCopied(true),
      (error: unknown) => setProblem(errorText(error)),
    );

  return (
    <dialog
      ref={dialog}
      aria-labelledby="doctor-title"
      onClose={onClose}
      onClick={(event) => event.target === dialog.current && dialog.current.close()}
      className="m-auto w-[min(36rem,calc(100vw-3rem))] rounded-xl border border-line bg-card p-0 text-ink backdrop:bg-black/70"
    >
      <div className="flex max-h-[calc(100vh-4rem)] flex-col">
        <h2 id="doctor-title" className="border-b border-line px-5 py-4 text-base font-semibold">
          Setup check
        </h2>
        <div className="min-h-40 overflow-y-auto px-5 py-2">
          {problem && <p className="py-3 break-words text-rose-300">{problem}</p>}
          {!report && !problem && <p className="py-3 text-soft">Checking hardware, engines and models…</p>}
          <dl>
            {rows.map(([name, value, good]) => (
              <div key={name} className="grid gap-x-3 gap-y-0.5 sm:grid-cols-[10rem_1fr] border-b border-line py-2.5 last:border-0">
                <dt className="text-soft">{name}</dt>
                <dd className={`min-w-0 break-words ${good ? "" : "text-amber-300"}`}>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
        <div className="flex justify-end gap-2 border-t border-line px-5 py-4">
          <button type="button" className="btn" disabled={!report} onClick={() => void copy()}>
            <Copy />
            {copied ? "Copied" : "Copy report"}
          </button>
          <button type="button" className="btn btn-primary" onClick={() => dialog.current?.close()}>
            Close
          </button>
        </div>
      </div>
    </dialog>
  );
}

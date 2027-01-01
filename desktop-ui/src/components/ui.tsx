/** The shared parts of every page. A page is a title, then sections, and a section is a card of rows. */
import { ChevronDown, FolderOpen, X } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { diskSize, pickFile, pickFolder } from "../lib/api";
import { share, timeLeft, type Job } from "../lib/downloads";

const slashes = (path: string) => path.replace(/^([A-Za-z]:)?\\.*/, (found) => found.replaceAll("\\", "/"));

export function Page({ title, text, children }: { title: string; text: string; children: ReactNode }) {
  return (
    <div className="scroll">
      <div className="page">
        <header>
          <h1 className="text-lg font-semibold">{title}</h1>
          <p className="mt-1 text-soft">{text}</p>
        </header>
        {children}
      </div>
    </div>
  );
}

export function Section({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <h2 className="heading">{title}</h2>
      {hint && <p className="hint mt-0.5">{hint}</p>}
      <div className="card mt-2.5 overflow-hidden">{children}</div>
    </section>
  );
}

/** A section that opens with a click, for settings that few people need. */
export function Drawer({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="card overflow-hidden">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full cursor-pointer items-center justify-between gap-6 px-4 py-3.5 text-left transition-colors hover:bg-raised">
        <span className="min-w-0">
          <span className="heading block">{title}</span>
          <span className="hint mt-0.5 block">{hint}</span>
        </span>
        <ChevronDown className={`size-4 shrink-0 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden />
      </button>
      {open && <div className="border-t border-line">{children}</div>}
    </section>
  );
}

interface RowProps {
  title: ReactNode;
  hint?: ReactNode;
  /** Gives the id for the control, so a click on the title reaches it. */
  children?: ReactNode | ((id: string) => ReactNode);
  /** Wide content under both columns, such as a progress bar. */
  below?: ReactNode;
}

export function Row({ title, hint, children, below }: RowProps) {
  const id = useId();
  const Title = typeof children === "function" ? "label" : "div";
  return (
    <div className="row">
      <Title className="min-w-0" {...(Title === "label" ? { htmlFor: id } : {})}>
        <span className="flex flex-wrap items-center gap-2 font-medium break-words">{title}</span>
        {hint && <span className="hint mt-0.5 block break-words">{hint}</span>}
      </Title>
      <div className="control">{typeof children === "function" ? children(id) : children}</div>
      {below && <div className="col-span-full min-w-0">{below}</div>}
    </div>
  );
}

export function SwitchRow({ title, hint, checked, disabled, onChange }: { title: string; hint: string; checked: boolean; disabled?: boolean; onChange: (on: boolean) => void }) {
  return (
    <Row title={title} hint={hint}>
      {(id) => <input id={id} type="checkbox" role="switch" className="switch" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />}
    </Row>
  );
}

export function TextRow({ title, hint, value, placeholder, onChange }: { title: string; hint?: string; value: string; placeholder?: string; onChange: (value: string) => void }) {
  return (
    <Row title={title} hint={hint}>
      {(id) => <input id={id} className="field" spellCheck={false} value={value} title={value || placeholder} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />}
    </Row>
  );
}

export function SelectRow({ title, hint, value, options, onChange }: { title: string; hint?: ReactNode; value: string; options: [string, string][]; onChange: (value: string) => void }) {
  return (
    <Row title={title} hint={hint}>
      {(id) => (
        <select id={id} className="field" value={value} onChange={(e) => onChange(e.target.value)}>
          {options.map(([key, text]) => (
            <option key={key} value={key}>
              {text}
            </option>
          ))}
        </select>
      )}
    </Row>
  );
}

interface NumberProps {
  title: string;
  hint?: string;
  /** Null shows an empty box. */
  value: number | null;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  /** With a slider, its range may be smaller than what the box allows. */
  slider?: { min: number; max: number };
  /** What an empty box means, such as "No limit". Without it, the box cannot be empty. */
  empty?: string;
  onChange: (value: number | null) => void;
}

export function NumberRow({ title, hint, value, min, max, step = 1, unit, slider, empty, onChange }: NumberProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    const text = draft?.trim();
    if (text === "" && empty) onChange(null);
    else if (text && Number.isFinite(Number(text))) {
      const limited = Math.min(Math.max(Number(text), min), max);
      onChange(step >= 1 ? Math.round(limited) : Number(limited.toFixed(2)));
    }
    setDraft(null);
  };
  return (
    <Row title={title} hint={hint}>
      {(id) => (
        <>
          {slider && <input type="range" aria-label={title} {...slider} step={step} value={value ?? slider.min} onChange={(e) => onChange(Number(e.target.value))} />}
          <div className={`relative ${slider ? "w-28 shrink-0" : "w-full"}`}>
            <input
              id={id}
              className={`field tabular-nums ${unit ? "pr-16" : ""}`}
              inputMode="decimal"
              placeholder={empty}
              value={draft ?? value ?? ""}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={commit}
              onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
            />
            {unit && <span className="hint pointer-events-none absolute top-2.5 right-3">{unit}</span>}
          </div>
        </>
      )}
    </Row>
  );
}

interface PathProps {
  title: string;
  hint?: ReactNode;
  value: string;
  placeholder?: string;
  extensions?: string[];
  folder?: boolean;
  onChange: (value: string) => void;
}

export function PathRow({ title, hint, value, placeholder, extensions, folder, onChange }: PathProps) {
  const browse = async () => {
    const path = await (folder ? pickFolder(title) : pickFile(title, extensions));
    if (path) onChange(slashes(path));
  };
  return (
    <Row title={title} hint={hint}>
      {(id) => (
        <>
          <input id={id} className="field" spellCheck={false} value={value} title={value || placeholder} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
          <button type="button" className="btn btn-icon" aria-label={`Browse: ${title}`} title="Browse" onClick={() => void browse()}>
            <FolderOpen />
          </button>
        </>
      )}
    </Row>
  );
}

/** One entry on each line. */
export function LinesRow({ title, hint, value, placeholder, onChange }: { title: string; hint?: string; value: string[]; placeholder?: string; onChange: (value: string[]) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <Row title={title} hint={hint}>
      {(id) => (
        <textarea
          id={id}
          className="field font-mono text-xs"
          rows={2}
          spellCheck={false}
          placeholder={placeholder}
          value={draft ?? value.join("\n")}
          onChange={(e) => {
            setDraft(e.target.value);
            onChange(e.target.value.split("\n").map((line) => line.trim()).filter(Boolean));
          }}
          onBlur={() => setDraft(null)}
        />
      )}
    </Row>
  );
}

const STEP_TEXT = {
  checking: "Checking",
  downloading: "Downloading",
  reconnecting: "Connection lost, trying again",
  installing: "Unpacking, this can take a few minutes",
  done: "Finishing",
  saved: "Finishing",
};

export function Progress({ job, label }: { job: Job | undefined; label: string }) {
  if (job?.state === "stopped") return <p className="hint">Stopped. What is already downloaded is kept.</p>;
  if (job?.state === "failed") {
    return (
      <p role="alert" className="text-xs break-words text-rose-300">
        {job.problem}
      </p>
    );
  }
  if (!job) return null;
  const percent = share(job);
  return (
    <div>
      <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(percent)} className="h-2 overflow-hidden rounded-full bg-zinc-800">
        <div className="h-full rounded-full bg-emerald-400 transition-[width] duration-500" style={{ width: `${percent}%` }} />
      </div>
      <p className="hint mt-1.5 flex flex-wrap justify-between gap-x-4 tabular-nums">
        <span>
          {job.step ? STEP_TEXT[job.step.state] : "Starting"} {Math.floor(percent)}%
        </span>
        {job.step?.total ? (
          <span>
            {diskSize(job.step.done ?? 0)} of {diskSize(job.step.total)}
          </span>
        ) : null}
        {timeLeft(job) && <span>{timeLeft(job)}</span>}
      </p>
    </div>
  );
}

export function StopButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="btn" onClick={onClick}>
      <X />
      Stop
    </button>
  );
}

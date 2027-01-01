import { Copy, Search, Trash2 } from "lucide-react";
import { useDeferredValue, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { Attempt } from "../App";
import { api, copyText, type Level, type LogLine } from "../lib/api";

const LEVELS = ["ALL", "INFO", "WARN", "ERROR"] as const;
const COLORS: Record<Level, string> = { INFO: "text-zinc-300", WARN: "text-amber-300", ERROR: "text-rose-300" };

interface Props {
  logs: LogLine[];
  active: boolean;
  attempt: Attempt;
  onClear: () => void;
}

export default function LogsView({ logs, active, attempt, onClear }: Props) {
  const [level, setLevel] = useState<(typeof LEVELS)[number]>("ALL");
  const [query, setQuery] = useState("");
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const needle = useDeferredValue(query.trim().toLowerCase());

  const shown = useMemo(
    () =>
      logs.filter(
        (line) => (level === "ALL" || line.level === level) && (!needle || line.text.toLowerCase().includes(needle) || line.source.toLowerCase().includes(needle)),
      ),
    [logs, level, needle],
  );

  useLayoutEffect(() => {
    if (follow && active && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown, follow, active]);

  const onScroll = () => {
    const el = box.current;
    if (follow && el && el.scrollHeight - el.scrollTop - el.clientHeight > 60) setFollow(false);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-semibold">Logs</h1>
          <p className="mt-1 text-soft">What LocalForge is doing. You only need this when something fails.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="mr-2 flex cursor-pointer items-center gap-2 text-xs font-medium text-soft">
            <input type="checkbox" role="switch" className="switch" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
            Auto-scroll
          </label>
          <button
            type="button"
            className="btn"
            disabled={!shown.length}
            onClick={() => void attempt(() => copyText(shown.map((l) => `[${l.source}] ${l.text}`).join("\n")), `Copied ${shown.length} ${shown.length === 1 ? "line" : "lines"}.`)}
          >
            <Copy />
            Copy
          </button>
          <button type="button" className="btn" disabled={!logs.length} onClick={() => void attempt(api.clearLogs).then((worked) => worked && onClear())}>
            <Trash2 />
            Clear
          </button>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <div className="segments" role="group" aria-label="Level">
          {LEVELS.map((name) => (
            <button key={name} type="button" aria-pressed={level === name} onClick={() => setLevel(name)}>
              {name}
            </button>
          ))}
        </div>
        <div className="relative min-w-40 flex-1">
          <Search className="pointer-events-none absolute top-2.5 left-3 size-4 text-zinc-500" aria-hidden />
          <input className="field pl-9" type="search" placeholder="Search the logs" aria-label="Search the logs" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
      </div>
      <div ref={box} onScroll={onScroll} tabIndex={0} role="log" aria-label="Log lines" aria-live="off" className="card min-h-40 flex-1 overflow-y-auto p-3 font-mono text-xs leading-5 select-text">
        {shown.length ? (
          shown.map((line) => (
            <div key={line.id} className="grid gap-x-3 sm:grid-cols-[6.5rem_1fr]">
              <span className="truncate text-zinc-500" title={line.source}>
                {line.source}
              </span>
              <span className={`min-w-0 break-words whitespace-pre-wrap ${COLORS[line.level]}`}>{line.text}</span>
            </div>
          ))
        ) : (
          <p className="font-sans text-sm text-soft">{logs.length ? "No line matches the filter." : "No log lines yet. They appear here when LocalForge is on."}</p>
        )}
      </div>
    </div>
  );
}

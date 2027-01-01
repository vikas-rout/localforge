import type { ServerState } from "../lib/api";

const LOOKS: Record<ServerState, { text: string; dot: string }> = {
  running: { text: "LocalForge is on", dot: "bg-emerald-400" },
  starting: { text: "Starting…", dot: "bg-amber-400 animate-pulse" },
  stopping: { text: "Stopping…", dot: "bg-amber-400 animate-pulse" },
  stopped: { text: "LocalForge is off", dot: "bg-zinc-500" },
  failed: { text: "Stopped with a problem", dot: "bg-rose-400" },
};

export default function StatusBadge({ state }: { state: ServerState }) {
  const look = LOOKS[state];
  return (
    <span role="status" className="inline-flex items-center gap-2 font-semibold whitespace-nowrap">
      <span aria-hidden className={`size-2.5 rounded-full ${look.dot}`} />
      {look.text}
    </span>
  );
}

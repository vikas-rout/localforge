import { Download, House, ScrollText, Settings2, SlidersHorizontal, type LucideIcon } from "lucide-react";

import type { ServerState } from "../lib/api";
import StatusBadge from "./StatusBadge";

export type Tab = "home" | "models" | "get" | "logs" | "settings";

const TABS: { id: Tab; label: string; icon: LucideIcon }[] = [
  { id: "home", label: "Home", icon: House },
  { id: "models", label: "Models", icon: SlidersHorizontal },
  { id: "get", label: "Get models", icon: Download },
  { id: "logs", label: "Logs", icon: ScrollText },
  { id: "settings", label: "Settings", icon: Settings2 },
];

interface Props {
  tab: Tab;
  state: ServerState;
  unsaved: boolean;
  /** Progress of the downloads, or null when there are none. */
  downloading: number | null;
  onSelect: (tab: Tab) => void;
}

export default function Sidebar({ tab, state, unsaved, downloading, onSelect }: Props) {
  return (
    <aside className="flex w-48 shrink-0 max-sm:w-15 flex-col border-r border-line p-3">
      <div className="flex h-10 items-center gap-2.5 px-2 font-semibold">
        <svg viewBox="248 200 528 560" className="size-5 shrink-0" aria-hidden>
          <path fill="currentColor" d="M248 404h528v84c-92 6-150 48-162 118h-34v64h98v84H346v-84h98v-64h-34c-12-64-66-100-162-108z" />
          <path className="fill-emerald-400" d="M512 212l34 78 78 34H400l78-34z" />
        </svg>
        <span className="max-sm:hidden">LocalForge</span>
      </div>
      <nav className="mt-4 flex flex-col gap-1" aria-label="Pages">
        {TABS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            aria-current={tab === id ? "page" : undefined}
            title={label}
            onClick={() => onSelect(id)}
            className={`relative flex h-9 cursor-pointer items-center gap-2.5 rounded-lg px-2.5 font-medium whitespace-nowrap transition-colors ${
              tab === id ? "bg-raised text-ink" : "text-soft hover:bg-card hover:text-ink"
            }`}
          >
            <Icon className="size-4 shrink-0" aria-hidden />
            <span className="max-sm:sr-only">{label}</span>
            {id === "models" && unsaved && <span title="Changes not saved" className="absolute top-1.5 left-6 size-2 rounded-full bg-amber-400" />}
            {id === "get" && downloading !== null && (
              <span className="ml-auto text-xs text-emerald-300 tabular-nums max-sm:absolute max-sm:inset-x-0 max-sm:-bottom-1 max-sm:text-center">{downloading}%</span>
            )}
          </button>
        ))}
      </nav>
      <div className="mt-auto px-2.5 pb-1 text-xs text-soft max-sm:hidden">
        <StatusBadge state={state === "failed" ? "stopped" : state} />
      </div>
    </aside>
  );
}

/** Everything that is being downloaded, kept in one place so every page shows the same progress. */
import { useCallback, useEffect, useState } from "react";

import { api, errorText, on, type DownloadStep } from "./api";

/** The key of the engine setup. Models use their file name. */
export const ENGINES = "engines";

export interface Job {
  state: "running" | "stopped" | "failed";
  step: DownloadStep | null;
  problem?: string;
  /** Speed in bytes a second, measured since this start. */
  speed: number;
  since: { at: number; done: number } | null;
}

export interface Downloads {
  jobs: Record<string, Job>;
  /** Gives true when it ran to the end. */
  start: (key: string, work: () => Promise<unknown>) => Promise<boolean>;
  stop: (key: string) => void;
  /** Progress of everything that runs, or null. */
  percent: number | null;
}

export const share = (job: Job | undefined): number => {
  const { done = 0, total = 0, state } = job?.step ?? {};
  // The last percent is for unpacking and checking.
  return total ? Math.min(state === "downloading" || state === "checking" ? 100 : 99, (done / total) * 100) : 0;
};

export function timeLeft(job: Job): string {
  const { done = 0, total = 0 } = job.step ?? {};
  if (job.step?.state !== "downloading" || job.speed < 1000) return "";
  const minutes = (total - done) / job.speed / 60;
  return minutes < 1 ? "less than a minute left" : minutes < 90 ? `about ${Math.round(minutes)} min left` : `about ${(minutes / 60).toFixed(1)} hours left`;
}

export function useDownloads(): Downloads {
  const [jobs, setJobs] = useState<Record<string, Job>>({});

  useEffect(
    () =>
      on("download", ({ file, step }) =>
        setJobs((before) => {
          const job = before[file];
          if (!job || job.state !== "running" || step.done === undefined) return before;
          const now = Date.now();
          const since = step.state === "downloading" ? (job.since ?? { at: now, done: step.done }) : null;
          const seconds = since ? (now - since.at) / 1000 : 0;
          const speed = since && seconds > 3 ? (step.done - since.done) / seconds : 0;
          return { ...before, [file]: { ...job, step, since, speed } };
        }),
      ),
    [],
  );

  const start = useCallback(async (key: string, work: () => Promise<unknown>) => {
    const set = (job: Partial<Job>) => setJobs((before) => ({ ...before, [key]: { step: null, ...before[key], state: "running", speed: 0, since: null, ...job } }));
    set({ problem: undefined });
    try {
      const finished = Boolean(await work());
      if (finished) {
        setJobs((before) => {
          const rest = { ...before };
          delete rest[key];
          return rest;
        });
      } else set({ state: "stopped" });
      return finished;
    } catch (error) {
      set({ state: "failed", problem: errorText(error) });
      return false;
    }
  }, []);

  const stop = useCallback((key: string) => void api.cancelDownload(key), []);
  const running = Object.values(jobs).filter((job) => job.state === "running");
  const sum = (key: "done" | "total") => running.reduce((all, job) => all + (job.step?.[key] ?? 0), 0);
  return { jobs, start, stop, percent: running.length ? Math.floor((100 * sum("done")) / Math.max(sum("total"), 1)) : null };
}

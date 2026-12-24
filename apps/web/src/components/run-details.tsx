"use client";

import { useEffect, useRef, useState } from "react";
import type { ServerConfig, Step } from "@/lib/types";
import { isFinished, type Tone, type View } from "@/lib/view";
import { Empty, Panel } from "./ui";

export function Plan({ steps, finished }: { steps: Step[]; finished: boolean }) {
  const done = steps.filter((step) => step.status === "done").length;
  const current = finished ? undefined : steps.find((step) => step.status === "pending")?.id;
  const active = useRef<HTMLLIElement>(null);
  useEffect(() => {
    void active.current?.scrollIntoView({ block: "nearest" });
  }, [current]);
  return (
    <Panel title="Plan" aside={steps.length > 0 && <p className="text-sm text-muted">{done} of {steps.length} verified</p>}>
      {steps.length === 0 ? <Empty>Steps appear here once a task is planned.</Empty> : (
        <ol tabIndex={0} aria-label="Steps" className="max-h-60 space-y-1 overflow-y-auto px-2 py-2 text-sm">
          {steps.map((step, index) => (
            <li
              key={step.id} ref={step.id === current ? active : undefined} aria-current={step.id === current ? "step" : undefined}
              className={`grid grid-cols-[1.5rem_1fr] gap-x-1 rounded-md px-2 py-1.5 ${step.id === current ? "bg-inset font-medium" : ""}`}
            >
              <span className={step.status === "done" ? "text-good" : "text-muted"}>
                {step.status === "done" ? <Check /> : index + 1}
              </span>
              <span className={`break-words ${step.status === "skipped" ? "text-muted line-through" : ""}`}>
                {step.description}
                {step.status === "done" && <span className="sr-only"> (verified)</span>}
              </span>
              {step.evidence && <span className="col-start-2 text-[13px] break-words text-muted">{step.evidence}</span>}
              {step.irreversible && step.status === "pending" && (
                <span className="col-start-2 text-[13px] font-normal text-attention">Will ask you first</span>
              )}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

function Check() {
  return (
    <svg viewBox="0 0 16 16" className="mt-0.5 size-4" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
      <path d="m3 8.5 3.2 3.2L13 5" />
    </svg>
  );
}

const TONE: Record<Tone, string> = {
  neutral: "", good: "text-good", bad: "text-bad", attention: "text-attention",
};

function clock(ts: string): string {
  return new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function Timeline({ view }: { view: View }) {
  return (
    <Panel title="Timeline" className="min-h-40 flex-1 max-lg:max-h-96">
      {view.timeline.length === 0 ? <Empty>Every action and check is listed here with its evidence.</Empty> : (
        <ol className="min-h-0 flex-1 overflow-y-auto px-4 py-2 text-sm" tabIndex={0} aria-label="Timeline, newest first">
          {view.timeline.toReversed().map(({ id, ts, tone, title, detail }) => (
            <li key={id} className="grid grid-cols-[1fr_auto] gap-x-3 py-1.5">
              <span className={`break-words ${TONE[tone]}`}>{title}</span>
              <time dateTime={ts} className="text-[13px] text-muted tabular-nums">{clock(ts)}</time>
              {detail && <span className="col-span-2 text-[13px] break-words text-muted">{detail}</span>}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

const LATENCIES: [key: string, label: string][] = [
  ["model", "Model call"],
  ["observe", "Read the page"],
  ["action", "Browser action"],
  ["verify", "Check the result"],
  ["voice_barge_in", "Go quiet when you talk"],
  ["interrupt_gate", "Block actions on “stop”"],
];

const ms = (value: number) => (value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString());

export function Measurements({ view, config }: { view: View; config: ServerConfig | null }) {
  const [open, setOpen] = useState(true);
  const { metrics } = view;
  const count = (key: string) => (metrics?.counters[key] ?? 0).toLocaleString();
  const rows = LATENCIES.flatMap(([key, label]) => {
    const latency = metrics?.latencies[key];
    return latency ? [{ key, label, latency }] : [];
  });
  const cost = metrics?.counters.cost_usd;
  const models = [...new Set(Object.values(config?.models ?? {}))].join(", ");
  return (
    <Panel
      title="Measurements"
      aside={
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="text-sm text-muted hover:text-ink">
          {open ? "Hide" : "Show"}
        </button>
      }
    >
      {open && (
        <div className="space-y-3 px-4 pt-1 pb-4 text-sm">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 [&_dd]:text-right [&_dd]:break-words [&_dt]:text-muted">
            <dt>Model</dt><dd>{models || "Not loaded"}</dd>
            {metrics && (
              <>
                <dt>Model calls</dt><dd>{count("model_calls")}</dd>
                {(metrics.counters.input_tokens ?? 0) > 0 && (
                  <><dt>Tokens in, out</dt><dd>{count("input_tokens")}, {count("output_tokens")}</dd></>
                )}
                {cost !== undefined && <><dt>Cost</dt><dd>${cost.toFixed(4)}</dd></>}
                <dt>Browser actions</dt><dd>{count("actions")}</dd>
                <dt>Recoveries</dt><dd>{count("recoveries_attempted")}</dd>
              </>
            )}
          </dl>
          {rows.length > 0 && (
            <table className="w-full tabular-nums">
              <caption className="sr-only">Latency in milliseconds for this task</caption>
              <thead className="text-muted">
                <tr>
                  <th scope="col" className="pb-1 text-left font-normal">Time in ms</th>
                  <th scope="col" className="pb-1 text-right font-normal">Median</th>
                  <th scope="col" className="pb-1 text-right font-normal">95th pct.</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(({ key, label, latency }) => (
                  <tr key={key}>
                    <th scope="row" className="py-0.5 text-left font-normal">{label}</th>
                    <td className="text-right">{ms(latency.p50_ms)}</td>
                    <td className="text-right">{ms(latency.p95_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {!metrics && <p className="text-muted">Measured while a task runs.</p>}
        </div>
      )}
    </Panel>
  );
}

export function RunDetails({ view, config }: { view: View; config: ServerConfig | null }) {
  return (
    <div className="flex min-h-0 flex-col gap-px bg-line lg:overflow-y-auto">
      <Plan steps={view.steps} finished={isFinished(view.task?.status)} />
      <Timeline view={view} />
      <Measurements view={view} config={config} />
    </div>
  );
}

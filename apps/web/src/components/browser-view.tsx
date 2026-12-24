"use client";

import { useRef, type KeyboardEvent, type PointerEvent, type WheelEvent } from "react";
import { useClient, useFrame } from "@/lib/hooks";
import type { TaskStatus } from "@/lib/types";
import type { View } from "@/lib/view";

const SPECIAL_KEYS = new Set([
  "Enter", "Escape", "Backspace", "Delete", "Home", "End", "PageUp", "PageDown", "ArrowUp", "ArrowDown", "ArrowLeft",
  "ArrowRight",
]);

export const STATUS: Record<TaskStatus, string> = {
  running: "Working",
  paused: "Paused",
  awaiting_approval: "Needs your approval",
  awaiting_user: "Waiting for you",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

const STATUS_TONE: Record<TaskStatus, string> = {
  running: "text-accent",
  paused: "text-attention",
  awaiting_approval: "text-attention",
  awaiting_user: "text-attention",
  completed: "text-good",
  failed: "text-bad",
  cancelled: "text-muted",
};

/** The live page. While the agent waits, clicks and keys go to the page itself. */
export function BrowserView({ view, children }: { view: View; children?: React.ReactNode }) {
  const client = useClient();
  const frame = useFrame(client);
  const surface = useRef<HTMLDivElement>(null);
  const status = view.task?.status;
  const usable = frame !== null && (status === "paused" || status === "awaiting_user");
  const box = status === "running" ? view.action?.box : null;

  const position = (event: PointerEvent | WheelEvent) => {
    const area = event.currentTarget.getBoundingClientRect();
    return {
      x: Math.max(0, ((event.clientX - area.left) / area.width) * (frame?.width ?? 0)),
      y: Math.max(0, ((event.clientY - area.top) / area.height) * (frame?.height ?? 0)),
    };
  };
  const press = (event: KeyboardEvent) => {
    // Tab keeps its usual meaning, so keyboard users can always leave the page view.
    if (event.ctrlKey || event.metaKey || event.altKey || event.key === "Tab") return;
    if (SPECIAL_KEYS.has(event.key)) client.send({ type: "browser.input", input: { kind: "key", key: event.key } });
    else if (event.key.length === 1) client.send({ type: "browser.input", input: { kind: "text", text: event.key } });
    else return;
    event.preventDefault();
    event.stopPropagation();
  };

  return (
    <section aria-label="Browser" className="flex min-h-0 min-w-0 flex-col bg-surface">
      <header className="flex min-h-10 items-center gap-3 border-b border-line px-4 text-sm">
        <p className="min-w-0 flex-1 truncate font-mono text-[13px] text-muted" title={view.page?.url}>
          {view.page?.url && view.page.url !== "about:blank" ? view.page.url : "No page open"}
        </p>
        {status && <p role="status" className={`shrink-0 font-medium ${STATUS_TONE[status]}`}>{STATUS[status]}</p>}
      </header>
      <div className="relative flex min-h-64 flex-1 items-center justify-center overflow-hidden bg-inset p-3 [container-type:size]">
        {frame ? (
          <div
            ref={surface}
            role={usable ? "application" : "img"}
            aria-label={usable ? "Live page. Click and type to use it yourself." : `Live view of ${view.page?.title || "the page"}`}
            tabIndex={usable ? 0 : -1}
            className={`relative max-h-full w-full border border-line ${usable ? "cursor-pointer" : ""}`}
            style={{ aspectRatio: `${frame.width} / ${frame.height}`, maxWidth: `calc((100cqh) * ${frame.width / frame.height})` }}
            onPointerDown={(event) => {
              if (!usable) return;
              surface.current?.focus();
              client.send({ type: "browser.input", input: { kind: "click", ...position(event) } });
            }}
            onWheel={(event) => {
              if (usable) client.send({ type: "browser.input", input: { kind: "scroll", ...position(event), delta: event.deltaY } });
            }}
            onKeyDown={usable ? press : undefined}
            onPaste={(event) => {
              const text = event.clipboardData.getData("text").slice(0, 1000);
              if (usable && text) client.send({ type: "browser.input", input: { kind: "text", text } });
            }}
          >
            {/* Frames are data URLs that change several times a second; next/image adds nothing. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={frame.src} alt="" draggable={false} className="size-full select-none" />
            {box && (
              <div
                aria-hidden data-testid="target"
                className="pointer-events-none absolute rounded-sm outline-3 outline-offset-2 outline-accent"
                style={{
                  left: `${(box.x / frame.width) * 100}%`, top: `${(box.y / frame.height) * 100}%`,
                  width: `${(box.width / frame.width) * 100}%`, height: `${(box.height / frame.height) * 100}%`,
                }}
              />
            )}
          </div>
        ) : (
          <p className="max-w-sm text-center text-sm text-muted">
            {status === "running" ? "Opening the browser" : "The page appears here as soon as a task starts."}
          </p>
        )}
        {children}
      </div>
      <p aria-live="polite" className="min-h-10 border-t border-line px-4 py-2.5 text-sm">
        {caption(view, usable)}
      </p>
    </section>
  );
}

function caption(view: View, usable: boolean): string {
  if (!view.task) return "Nothing running.";
  switch (view.task.status) {
    case "running":
      return view.action?.text ?? "Looking at the page";
    case "paused":
      return usable ? "Paused. You can click and type in the page yourself, then resume." : "Paused.";
    case "awaiting_user":
      return view.waiting || "Tell it how to continue.";
    case "awaiting_approval":
      return view.approval?.summary ?? "Waiting for your approval.";
    default:
      return view.task.result || STATUS[view.task.status];
  }
}

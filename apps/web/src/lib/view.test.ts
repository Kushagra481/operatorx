import { describe, expect, it } from "vitest";
import type { EventPayloads, EventType, OperatorEvent } from "./types";
import { emptyView, reduce, type View } from "./view";

let seq = 0;

function event<T extends EventType>(type: T, payload: EventPayloads[T], task = "t1", live = false): OperatorEvent {
  seq += live ? 0 : 1;
  const ts = "2026-01-01T00:00:00Z";
  return { event_id: `${type}-${seq}`, seq: live ? null : seq, type, ts, task_id: task, payload } as OperatorEvent;
}

const outcome = { result: "Done.", reason: "", unfinished: [] };
const approval = {
  id: "a1", category: "message", summary: 'Click "Send"', site: "x.example", account: "", values: {},
  reason: "", expires_at: "",
};

function play(...events: OperatorEvent[]): View {
  return events.reduce(reduce, emptyView);
}

const started = () => [
  event("task.created", { goal: "g", queued: false }), event("task.started", { goal: "g" }),
];

describe("view", () => {
  it("ignores events it has already applied, so replay is harmless", () => {
    const history = [...started(), event("conversation.message", { role: "user", text: "hi", source: "text" })];
    const once = play(...history);
    expect(history.reduce(reduce, once)).toEqual(once);
  });

  it("follows a task through approval to completion", () => {
    let view = play(...started(), event("approval.required", approval));
    expect(view.task?.status).toBe("awaiting_approval");
    expect(view.approval?.id).toBe("a1");
    view = reduce(view, event("approval.received", { approval_id: "a1", decision: "approved" }));
    expect(view.approval).toBeNull();
    expect(view.task?.status).toBe("running");
    view = reduce(view, event("task.completed", outcome));
    expect(view.task).toMatchObject({ status: "completed", result: "Done." });
  });

  it("does not drop a newer approval when an older one is voided", () => {
    const view = play(
      ...started(), event("approval.required", approval), event("approval.required", { ...approval, id: "a2" }),
      event("approval.received", { approval_id: "a1", decision: "void" }),
    );
    expect(view.approval?.id).toBe("a2");
  });

  it("stays paused when the goal changes during a pause", () => {
    const view = play(
      ...started(), event("task.paused", { reason: "" }), event("task.goal_updated", { goal: "g2", correction: "c" }),
    );
    expect(view.task?.status).toBe("paused");
  });

  it("keeps the running task when a queued one is cancelled", () => {
    const view = play(
      ...started(), event("task.created", { goal: "later", queued: true }, "t2"),
      event("task.cancelled", outcome, "t2"),
    );
    expect(view.queued).toEqual([]);
    expect(view.task).toMatchObject({ id: "t1", status: "running" });
  });

  it("applies live-only events without moving the replay position", () => {
    const before = play(...started());
    const after = reduce(before, event("voice.transcript.partial", { utterance_id: "u", text: "sto" }, "t1", true));
    expect(after.heard).toBe("sto");
    expect(after.lastSeq).toBe(before.lastSeq);
  });
});

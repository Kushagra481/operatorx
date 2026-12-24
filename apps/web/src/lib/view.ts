import type { Approval, Box, Metrics, OperatorEvent, Step, TaskStatus, VoiceActivity } from "./types";

export type Tone = "neutral" | "good" | "bad" | "attention";

export interface TimelineEntry {
  id: string;
  ts: string;
  tone: Tone;
  title: string;
  detail: string;
}

export interface Message {
  id: string;
  role: "user" | "agent";
  text: string;
  spoken: boolean;
}

export interface Task {
  id: string;
  goal: string;
  status: TaskStatus;
  result: string;
}

/** Everything the dashboard shows, derived only from events the server sent. */
export interface View {
  lastSeq: number;
  task: Task | null;
  queued: { id: string; goal: string }[];
  steps: Step[];
  messages: Message[];
  heard: string;
  approval: Approval | null;
  waiting: string;
  timeline: TimelineEntry[];
  page: { url: string; title: string } | null;
  action: { id: string; text: string; box: Box | null } | null;
  metrics: Metrics | null;
  voice: VoiceActivity;
  voiceError: string;
}

export const emptyView: View = {
  lastSeq: 0,
  task: null,
  queued: [],
  steps: [],
  messages: [],
  heard: "",
  approval: null,
  waiting: "",
  timeline: [],
  page: null,
  action: null,
  metrics: null,
  voice: "off",
  voiceError: "",
};

const MAX_ENTRIES = 300;

export function isFinished(status: TaskStatus | undefined): boolean {
  return status === "completed" || status === "failed" || status === "cancelled";
}

/** Recovery strategies and errors arrive as identifiers such as `return_and_retry`. */
const words = (identifier: string) => identifier.replaceAll("_", " ");

const VERBS: Record<string, string> = {
  navigate: "Open",
  click: "Click",
  double_click: "Double-click",
  hover: "Hover over",
  fill: "Fill in",
  type: "Type into",
  select_option: "Choose in",
  press_key: "Press key",
  scroll: "Scroll",
  read_page: "Read page",
  extract_content: "Read page",
  upload_file: "Upload file to",
  wait_for: "Wait for page",
  go_back: "Go back",
  go_forward: "Go forward",
  switch_tab: "Switch tab",
  close_tab: "Close tab",
};

export function describeAction(type: string, label: string): string {
  const verb = VERBS[type] ?? words(type);
  return label ? `${verb} “${label}”` : verb;
}

function withStatus(view: View, status: TaskStatus): View {
  return view.task ? { ...view, task: { ...view.task, status } } : view;
}

function withEntry(view: View, event: OperatorEvent, tone: Tone, title: string, detail = ""): View {
  const entry = { id: event.event_id, ts: event.ts, tone, title, detail };
  return { ...view, timeline: [...view.timeline, entry].slice(-MAX_ENTRIES) };
}

function begin(view: View, id: string, goal: string): View {
  if (view.task?.id === id) return withStatus(view, "running");
  return {
    ...view,
    task: { id, goal, status: "running", result: "" },
    queued: view.queued.filter((queued) => queued.id !== id),
    steps: [],
    approval: null,
    waiting: "",
    action: null,
    metrics: null,
  };
}

/** Apply one event. Pure, so replaying the stored history always rebuilds the same view. */
export function reduce(current: View, event: OperatorEvent): View {
  if (event.seq !== null && event.seq <= current.lastSeq) return current;
  const view = event.seq === null ? current : { ...current, lastSeq: event.seq };
  switch (event.type) {
    case "task.created": {
      const { goal, queued } = event.payload;
      const id = event.task_id ?? "";
      if (!queued) return begin(view, id, goal);
      return { ...view, queued: [...view.queued, { id, goal }] };
    }
    case "task.started":
      return withEntry(
        begin(view, event.task_id ?? "", event.payload.goal), event, "neutral", "Task started", event.payload.goal,
      );
    case "task.paused":
      return withEntry(
        { ...withStatus(view, "paused"), action: null }, event, "attention", "Paused",
        event.payload.reason,
      );
    case "task.resumed":
      return withEntry({ ...withStatus(view, "running"), waiting: "" }, event, "neutral", "Resumed");
    case "task.goal_updated":
      return withEntry(
        { ...withRunning(view), waiting: "" }, event, "attention", "Plan changed on request", event.payload.correction,
      );
    case "task.waiting":
      return withEntry(
        { ...withStatus(view, "awaiting_user"), waiting: event.payload.message, action: null }, event, "attention",
        "Waiting for you", event.payload.message,
      );
    case "task.completed":
      return finish(view, event, "completed", "good", "Task completed");
    case "task.failed":
      return finish(view, event, "failed", "bad", "Task failed");
    case "task.cancelled":
      return finish(view, event, "cancelled", "attention", "Task cancelled");
    case "plan.updated":
      return { ...view, steps: event.payload.steps };
    case "browser.observation":
      return { ...view, page: { url: event.payload.url, title: event.payload.title } };
    case "browser.action.started": {
      const { action_id, type, label, box } = event.payload;
      const text = describeAction(type, label);
      return withEntry({ ...view, action: { id: action_id, text, box } }, event, "neutral", text);
    }
    case "browser.action.completed":
      return view;
    case "browser.action.failed": {
      const { type, label, message } = event.payload;
      return withEntry({ ...view, action: null }, event, "bad", `Failed: ${describeAction(type, label)}`, message);
    }
    case "verification.completed": {
      const { passed, evidence, step } = event.payload;
      return withEntry(
        { ...view, action: null }, event, passed ? "good" : "bad", passed ? "Verified" : "Not verified",
        evidence || step,
      );
    }
    case "policy.blocked":
      return withEntry(view, event, "bad", "Blocked by policy", event.payload.reason);
    case "recovery.attempted":
      return withEntry(
        view, event, "attention", `Recovering: ${words(event.payload.strategy)}`, event.payload.message,
      );
    case "approval.required":
      return withEntry(
        { ...withStatus(view, "awaiting_approval"), approval: event.payload, action: null }, event, "attention",
        "Approval needed", event.payload.summary,
      );
    case "approval.received":
      return decide(view, event.payload.approval_id, event.payload.decision, event);
    case "instruction.received":
      // A free-form reply puts a waiting task back to work without a separate event.
      return event.payload.intent === "PROVIDE_INFORMATION" ? { ...withRunning(view), waiting: "" } : view;
    case "conversation.message": {
      const { role, text, source } = event.payload;
      const message = { id: event.event_id, role, text, spoken: source === "voice" };
      return {
        ...view, heard: role === "user" ? "" : view.heard, messages: [...view.messages, message].slice(-MAX_ENTRIES),
      };
    }
    case "voice.state":
      return { ...view, voice: event.payload.state, voiceError: event.payload.state === "off" ? "" : view.voiceError };
    case "voice.transcript.partial":
      return { ...view, heard: event.payload.text };
    case "voice.transcript.final":
      return { ...view, heard: "", voiceError: "" };
    case "voice.interrupted":
      return withEntry(view, event, "neutral", "Speech stopped", event.payload.reason);
    case "voice.error":
      return withEntry({ ...view, voiceError: event.payload.message }, event, "bad", "Problem", event.payload.message);
    case "metrics.updated":
      return { ...view, metrics: event.payload };
    case "browser.screenshot":
    case "voice.output.started":
    case "voice.output.audio":
    case "voice.output.completed":
      return view;
  }
  // An event type added by a newer server.
  return view;
}

/** Back to work after an answer, unless the user has paused the task. */
function withRunning(view: View): View {
  return view.task?.status === "paused" ? view : withStatus(view, "running");
}

function finish(
  view: View,
  event: Extract<OperatorEvent, { type: "task.completed" | "task.failed" | "task.cancelled" }>,
  status: TaskStatus,
  tone: Tone,
  title: string,
): View {
  const { result, reason } = event.payload;
  const queued = view.queued.filter((task) => task.id !== event.task_id);
  // A queued task can be cancelled while another one is running.
  if (view.task?.id !== event.task_id) return withEntry({ ...view, queued }, event, tone, title, reason);
  const task = { ...view.task, status, result };
  return withEntry({ ...view, task, queued, approval: null, waiting: "", action: null }, event, tone, title, reason);
}

function decide(view: View, id: string, decision: "approved" | "rejected" | "void", event: OperatorEvent): View {
  const cleared = { ...view, approval: view.approval?.id === id ? null : view.approval };
  switch (decision) {
    case "approved":
      return withEntry(withRunning(cleared), event, "good", "You approved the action");
    case "rejected":
      return withEntry(withStatus(cleared, "awaiting_user"), event, "attention", "You rejected the action");
    case "void":
      return withRunning(cleared);
  }
}

/** Wire types. They mirror the Pydantic models in `operatorx.events` and `operatorx_api.schemas`. */

export type TaskStatus =
  | "running"
  | "paused"
  | "awaiting_approval"
  | "awaiting_user"
  | "completed"
  | "failed"
  | "cancelled";

export interface Step {
  id: string;
  description: string;
  irreversible: boolean;
  status: "pending" | "done" | "skipped";
  evidence: string;
}

export interface Approval {
  id: string;
  category: string;
  summary: string;
  site: string;
  account: string;
  values: Record<string, string>;
  reason: string;
  expires_at: string;
}

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Latency {
  count: number;
  mean_ms: number;
  p50_ms: number;
  p95_ms: number;
}

export interface Metrics {
  counters: Record<string, number>;
  latencies: Record<string, Latency>;
}

export type VoiceMode = "continuous" | "push_to_talk";
export type VoiceActivity = "listening" | "hearing" | "thinking" | "speaking" | "off";
export type VoiceProvider = "browser" | "openai_realtime" | "modular" | "fake";

interface Outcome {
  result: string;
  reason: string;
  unfinished: string[];
}

export interface EventPayloads {
  "task.created": { goal: string; queued: boolean };
  "task.started": { goal: string };
  "task.paused": { reason: string };
  "task.resumed": { reason: string };
  "task.completed": Outcome;
  "task.failed": Outcome;
  "task.cancelled": Outcome;
  "task.goal_updated": { goal: string; correction: string };
  "task.waiting": { kind: string; message: string };
  "plan.updated": { steps: Step[] };
  "browser.observation": { url: string; title: string; elements: number; errors: string[] };
  "browser.action.started": {
    action_id: string;
    type: string;
    label: string;
    reason: string;
    box: Box | null;
  };
  "browser.action.completed": { action_id: string; type: string; label: string; duration_ms: number };
  "browser.action.failed": { action_id: string; type: string; label: string; message: string };
  "browser.screenshot": { jpeg: string; width: number; height: number };
  "policy.blocked": { action: string; label: string; category: string; reason: string };
  "recovery.attempted": { strategy: string; error: string; message: string; step: string };
  "verification.completed": { passed: boolean; method: string; evidence: string; step: string };
  "instruction.received": { intent: string; text: string; source: string };
  "approval.required": Approval;
  "approval.received": { approval_id: string; decision: "approved" | "rejected" | "void" };
  "conversation.message": { role: "user" | "agent"; text: string; source: string };
  "voice.state": { state: VoiceActivity; provider: VoiceProvider; mode: VoiceMode };
  "voice.transcript.partial": { utterance_id: string; text: string };
  "voice.transcript.final": { utterance_id: string; text: string };
  "voice.output.started": { utterance_id: string; text: string };
  "voice.output.audio": { utterance_id: string; pcm16: string };
  "voice.output.completed": { utterance_id: string };
  "voice.interrupted": { utterance_id: string; reason: string };
  "voice.error": { message: string };
  "metrics.updated": Metrics;
}

export type EventType = keyof EventPayloads;

interface Envelope<T extends EventType> {
  event_id: string;
  /** Null for live-only events, which are never replayed. */
  seq: number | null;
  type: T;
  ts: string;
  task_id: string | null;
  payload: EventPayloads[T];
}

export type OperatorEvent = { [T in EventType]: Envelope<T> }[EventType];

export type UserInput =
  | { kind: "click"; x: number; y: number }
  | { kind: "scroll"; x: number; y: number; delta: number }
  | { kind: "key"; key: string }
  | { kind: "text"; text: string };

export type ClientMessage =
  | { type: "say"; text: string }
  | { type: "voice.start"; mode: VoiceMode }
  | { type: "voice.stop" | "voice.interrupt" | "voice.end_turn" }
  | { type: "voice.transcript"; text: string; final: boolean; utterance_id: string }
  | { type: "voice.output_done"; utterance_id: string }
  | { type: "browser.input"; input: UserInput };

export interface ServerConfig {
  models: Record<string, string>;
  rules_only: boolean;
  voice_provider: VoiceProvider;
  profiles_available: boolean;
}

export interface SessionInfo {
  id: string;
  browser_profile: string | null;
  last_seq: number;
}

export interface Memory {
  preferences: { key: string; value: string }[];
  episodes: { task_id: string; goal: string; status: string; created_at: string }[];
}

export interface Profiles {
  available: boolean;
  profiles: { name: string; updated_at: string }[];
}

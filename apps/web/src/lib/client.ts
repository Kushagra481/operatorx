import type { ClientMessage, OperatorEvent, ServerConfig, SessionInfo } from "./types";
import { emptyView, reduce, type View } from "./view";

/** Empty when the API serves the dashboard itself, which makes every request same-origin. */
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Connection = "connecting" | "live" | "offline" | "unauthorized" | "elsewhere";

export interface Snapshot {
  connection: Connection;
  view: View;
  config: ServerConfig | null;
  session: SessionInfo | null;
  /** The last request that failed, in words the user can act on. */
  error: string;
}

export interface Frame {
  src: string;
  width: number;
  height: number;
}

const SESSION_KEY = "operatorx.session";
const TOKEN_KEY = "operatorx.token";
const MAX_DELAY_MS = 8000;
const CLOSED = { notFound: 4404, elsewhere: 4409 };
const initial: Snapshot = { connection: "connecting", view: emptyView, config: null, session: null, error: "" };

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

/** Owns the connection. React reads snapshots; speech and audio listen to live events. */
export class OperatorClient {
  private snapshot = initial;
  private frame: Frame | null = null;
  private readonly watchers = new Set<() => void>();
  private readonly frameWatchers = new Set<() => void>();
  private readonly listeners = new Set<(event: OperatorEvent) => void>();
  private socket: WebSocket | null = null;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private failures = 0;
  /** Bumped on every (re)start, so answers to an abandoned attempt are ignored. */
  private attempt = 0;

  // -- reading ---------------------------------------------------------------------------------

  subscribe = (watcher: () => void) => {
    this.watchers.add(watcher);
    return () => void this.watchers.delete(watcher);
  };

  getSnapshot = () => this.snapshot;

  static serverSnapshot = () => initial;

  subscribeFrame = (watcher: () => void) => {
    this.frameWatchers.add(watcher);
    return () => void this.frameWatchers.delete(watcher);
  };

  getFrame = () => this.frame;

  /** Receive events as they happen. Replayed history is not delivered here. */
  onLive(listener: (event: OperatorEvent) => void): () => void {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  }

  private set(change: Partial<Snapshot>) {
    this.snapshot = { ...this.snapshot, ...change };
    this.watchers.forEach((notify) => notify());
  }

  private setFrame(frame: Frame | null) {
    this.frame = frame;
    this.frameWatchers.forEach((notify) => notify());
  }

  // -- connection ------------------------------------------------------------------------------

  start = () => {
    this.stop();
    void this.connect(this.attempt);
  };

  stop = () => {
    this.attempt += 1;
    clearTimeout(this.retry);
    this.socket?.close();
    this.socket = null;
  };

  private async connect(attempt: number) {
    if (this.snapshot.connection !== "offline") this.set({ connection: "connecting" });
    try {
      const config = await this.request<ServerConfig>("GET", "/config");
      const session = await this.openSession();
      if (attempt !== this.attempt) return;
      this.set({ config, session });
      this.listen(session, attempt);
    } catch (error) {
      if (attempt !== this.attempt) return;
      if (error instanceof ApiError && error.status === 401) this.set({ connection: "unauthorized" });
      else this.reconnect(attempt);
    }
  }

  private async openSession(): Promise<SessionInfo> {
    const known = sessionStorage.getItem(SESSION_KEY);
    if (known) {
      try {
        return await this.request<SessionInfo>("GET", `/sessions/${known}`);
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) throw error;
      }
    }
    return this.createSession(null);
  }

  private async createSession(profile: string | null): Promise<SessionInfo> {
    const session = await this.request<SessionInfo>("POST", "/sessions", { browser_profile: profile });
    sessionStorage.setItem(SESSION_KEY, session.id);
    this.set({ view: emptyView });
    this.setFrame(null);
    return session;
  }

  private listen(session: SessionInfo, attempt: number) {
    const token = sessionStorage.getItem(TOKEN_KEY);
    const url = `${(API_URL || window.location.origin).replace(/^http/, "ws")}/ws/v1/sessions/${session.id}?after_seq=${this.snapshot.view.lastSeq}`;
    // Browsers cannot set headers on a WebSocket, so the token travels as a subprotocol.
    const socket = new WebSocket(url, ["operatorx.v1", ...(token ? [`bearer.${token}`] : [])]);
    this.socket = socket;
    socket.onopen = () => {
      this.failures = 0;
      this.set({ connection: "live", error: "" });
    };
    socket.onmessage = (message: MessageEvent<string>) => {
      this.receive(JSON.parse(message.data) as OperatorEvent, session.last_seq);
    };
    socket.onclose = ({ code }) => {
      if (attempt !== this.attempt) return;
      if (code === CLOSED.elsewhere) return this.set({ connection: "elsewhere" });
      if (code === CLOSED.notFound) sessionStorage.removeItem(SESSION_KEY);
      this.reconnect(attempt);
    };
  }

  private reconnect(attempt: number) {
    const delay = Math.min(MAX_DELAY_MS, 500 * 2 ** this.failures);
    this.failures += 1;
    this.set({ connection: "offline" });
    this.retry = setTimeout(() => void this.connect(attempt), delay);
  }

  private receive(event: OperatorEvent, history: number) {
    if (event.type === "browser.screenshot") {
      const { jpeg, width, height } = event.payload;
      return this.setFrame({ src: `data:image/jpeg;base64,${jpeg}`, width, height });
    }
    const view = reduce(this.snapshot.view, event);
    if (view !== this.snapshot.view) this.set({ view });
    if (event.seq === null || event.seq > history) this.listeners.forEach((listener) => listener(event));
  }

  // -- commands --------------------------------------------------------------------------------

  send = (message: ClientMessage): boolean => {
    if (this.socket?.readyState !== WebSocket.OPEN) {
      this.set({ error: "Not connected to the OperatorX server. Trying again." });
      return false;
    }
    this.socket.send(JSON.stringify(message));
    return true;
  };

  sendAudio = (pcm: ArrayBuffer) => {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(pcm);
  };

  /** Act on the current task and show a failure instead of throwing it away. */
  command = async (action: "pause" | "resume" | "cancel" | "approve", body: object = {}) => {
    const task = this.snapshot.view.task;
    if (!task) return;
    try {
      await this.request("POST", `/tasks/${task.id}/${action}`, body);
      this.set({ error: "" });
    } catch (error) {
      this.set({ error: error instanceof Error ? error.message : "The request failed." });
    }
  };

  newSession = async (profile: string | null) => {
    this.stop();
    const previous = this.snapshot.session;
    try {
      await this.createSession(profile);
      if (previous) await this.request("DELETE", `/sessions/${previous.id}`);
    } finally {
      this.start();
    }
  };

  setToken = (token: string) => {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
    this.start();
  };

  dismissError = () => this.set({ error: "" });

  request = async <T = void>(method: string, path: string, body?: object): Promise<T> => {
    const headers = new Headers();
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    const form = body instanceof FormData;
    if (body && !form) headers.set("Content-Type", "application/json");
    const response = await fetch(`${API_URL}/api/v1${path}`, {
      method, headers, body: form ? body : body && JSON.stringify(body),
    }).catch(() => {
      throw new Error("The OperatorX server did not answer.");
    });
    const text = await response.text();
    if (!response.ok) throw new ApiError(response.status, problem(text, response.status));
    return (text ? JSON.parse(text) : undefined) as T;
  };
}

function problem(text: string, status: number): string {
  try {
    const { detail } = JSON.parse(text) as { detail?: string | { msg: string }[] };
    if (typeof detail === "string") return detail;
    if (detail?.[0]) return detail[0].msg;
  } catch {
    // Not JSON, for example an error page from a reverse proxy.
  }
  return `The server answered with error ${status}.`;
}

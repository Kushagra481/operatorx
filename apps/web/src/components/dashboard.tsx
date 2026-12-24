"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { API_URL, OperatorClient, type Connection } from "@/lib/client";
import { ClientContext, useSnapshot, useVoice } from "@/lib/hooks";
import { isFinished } from "@/lib/view";
import { ApprovalDialog } from "./approval";
import { BrowserView } from "./browser-view";
import { Conversation } from "./conversation";
import { RunDetails } from "./run-details";
import { SettingsDialog } from "./settings";
import { Button, inputClass } from "./ui";
import { VoicePanel } from "./voice-panel";

const CONNECTION: Record<Connection, string> = {
  connecting: "Connecting",
  live: "Connected",
  offline: `No answer from ${API_URL || "the server"}. Trying again`,
  unauthorized: "Access token needed",
  elsewhere: "This session runs on another server",
};

function toggleTheme() {
  const { dataset } = document.documentElement;
  dataset.theme = dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("operatorx.theme", dataset.theme);
}

/** Keys work anywhere except while typing or using a control that needs the key itself. */
function isTyping(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest("input, textarea, select, dialog, [role=application]") !== null;
}

export function Dashboard() {
  const [client] = useState(() => new OperatorClient());
  const snapshot = useSnapshot(client);
  const { connection, view, config, session, error } = snapshot;
  const voice = useVoice(client, snapshot);
  const [draft, setDraft] = useState("");
  const [settings, setSettings] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    client.start();
    return client.stop;
  }, [client]);

  const status = view.task?.status;
  const active = status !== undefined && !isFinished(status);
  const paused = status === "paused";
  const emergency = () => void client.command("cancel", { immediate: true });
  const pauseOrResume = () => void client.command(paused ? "resume" : "pause");

  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (event.key === "Escape" && event.shiftKey) {
        event.preventDefault();
        if (active) void client.command("cancel", { immediate: true });
        return;
      }
      if (event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target)) return;
      if (event.key === "/") {
        event.preventDefault();
        input.current?.focus();
      } else if (event.key === "p" && active) {
        void client.command(paused ? "resume" : "pause");
      } else if (event.key === " " && !(event.target instanceof HTMLButtonElement) && voice.on) {
        event.preventDefault();
        if (!event.repeat) voice.hold(true);
      }
    };
    const up = (event: KeyboardEvent) => {
      if (event.key === " " && voice.held) voice.hold(false);
    };
    addEventListener("keydown", down);
    addEventListener("keyup", up);
    return () => {
      removeEventListener("keydown", down);
      removeEventListener("keyup", up);
    };
  }, [client, active, paused, voice]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const text = draft.trim();
    if (text && client.send({ type: "say", text })) setDraft("");
  };

  return (
    <ClientContext value={client}>
      <div className="flex min-h-dvh flex-col lg:h-dvh">
        <header className="flex min-h-12 flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-surface px-4 py-1.5">
          <h1 className="text-base font-semibold">OperatorX</h1>
          <p role="status" className={`mr-auto text-sm ${connection === "live" ? "text-muted" : "text-attention"}`}>
            {CONNECTION[connection]}
          </p>
          <Button onClick={toggleTheme} aria-label="Switch between light and dark">Theme</Button>
          <Button onClick={() => setSettings(true)} disabled={!session}>Access and memory</Button>
        </header>

        {connection === "unauthorized" ? <TokenForm onSubmit={client.setToken} /> : (
          <main className="grid flex-1 gap-px bg-line lg:min-h-0 lg:grid-cols-[19rem_minmax(0,1fr)_21rem]">
            <div className="order-2 flex min-h-0 flex-col bg-surface lg:order-none">
              <VoicePanel
                voice={voice} activity={view.voice} serverError={view.voiceError} provider={config?.voice_provider}
                available={connection === "live"}
              />
              <div className="border-y border-line px-4 py-3 text-sm">
                <h2 className="font-semibold">Current task</h2>
                <p className="mt-0.5 line-clamp-4 break-words text-muted" title={view.task?.goal}>{view.task?.goal ?? "None yet"}</p>
                {view.queued.length > 0 && <p className="mt-1">{view.queued.length} more waiting</p>}
              </div>
              <div className="max-h-96 min-h-40 flex-1 overflow-y-auto lg:max-h-none" tabIndex={0} aria-label="Conversation" role="region">
                <Conversation
                  messages={view.messages} heard={view.heard} rulesOnly={config?.rules_only ?? false}
                  onExample={(text) => {
                    setDraft(text);
                    input.current?.focus();
                  }}
                />
              </div>
            </div>
            <div className="order-1 grid min-h-[60dvh] lg:order-none lg:min-h-0">
              <BrowserView view={view}>
                {view.approval && status === "awaiting_approval" && (
                  <ApprovalDialog key={view.approval.id} approval={view.approval} />
                )}
              </BrowserView>
            </div>
            <div className="order-3 min-h-0 lg:order-none lg:grid">
              <RunDetails view={view} config={config} />
            </div>
          </main>
        )}

        <footer className="sticky bottom-0 border-t border-line bg-surface px-4 py-3">
          {error && (
            <p role="alert" className="mb-2 flex items-center justify-between gap-3 text-sm text-bad">
              {error}
              <button type="button" className="underline" onClick={client.dismissError}>Dismiss</button>
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={pauseOrResume} disabled={!active} title="P">{paused ? "Resume" : "Pause"}</Button>
            <Button onClick={() => void client.command("cancel")} disabled={!active}>Stop task</Button>
            <Button variant="emergency" onClick={emergency} disabled={!active} title="Shift + Escape. Closes the browser at once.">
              Emergency stop
            </Button>
            <form onSubmit={submit} className="flex min-w-64 flex-1 gap-2">
              <input
                ref={input} value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={4000}
                aria-label={active ? "Tell the agent something" : "Describe a task"} title="Press / to type here"
                placeholder={active ? "Correct it, ask a question, or add details" : "What should it do in the browser?"}
                className={inputClass}
              />
              <Button type="submit" variant="primary" disabled={connection !== "live" || !draft.trim()}>Send</Button>
            </form>
          </div>
        </footer>
      </div>
      {settings && session && (
        <SettingsDialog session={session.id} profile={session.browser_profile} onClose={() => setSettings(false)} />
      )}
    </ClientContext>
  );
}

function TokenForm({ onSubmit }: { onSubmit: (token: string) => void }) {
  const [token, setToken] = useState("");
  return (
    <main className="grid flex-1 place-items-center p-6">
      <form
        className="w-full max-w-sm space-y-3" onSubmit={(event) => {
          event.preventDefault();
          onSubmit(token.trim());
        }}
      >
        <h2 className="text-lg font-semibold">Enter the access token</h2>
        <p className="text-sm text-muted">It is the OPERATORX_API_TOKEN value set on the server. This tab keeps it until you close it.</p>
        <input
          type="password" required aria-label="Access token" autoComplete="off" value={token} className={inputClass}
          onChange={(event) => setToken(event.target.value)}
        />
        <Button type="submit" variant="primary">Connect</Button>
      </form>
    </main>
  );
}

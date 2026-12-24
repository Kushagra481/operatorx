"use client";

import type { VoiceControls } from "@/lib/hooks";
import type { VoiceActivity, VoiceProvider } from "@/lib/types";
import { Button } from "./ui";

const ACTIVITY: Record<VoiceActivity, string> = {
  listening: "Listening",
  hearing: "Hearing you",
  thinking: "Working out what you meant",
  speaking: "Speaking. Talk over it to interrupt",
  off: "Microphone off",
};

const PRIVACY: Record<VoiceProvider, string> = {
  browser: "Your browser turns speech into text. Some browsers use their maker's cloud service for this.",
  openai_realtime: "Audio goes to the realtime voice service set up on the server.",
  modular: "Audio goes to the speech models set up on the server.",
  fake: "The server uses a test voice that hears nothing.",
};

export function VoicePanel({
  voice, activity, serverError, provider, available,
}: {
  voice: VoiceControls;
  activity: VoiceActivity;
  serverError: string;
  provider: VoiceProvider | undefined;
  available: boolean;
}) {
  const push = voice.mode === "push_to_talk";
  const waitingForKey = voice.on && push && !voice.held && activity !== "speaking";
  const status = voice.starting ? "Starting the microphone" : waitingForKey ? "Hold to talk" : ACTIVITY[voice.on ? activity : "off"];
  const problem = voice.error || serverError;
  return (
    <section aria-label="Voice" className="space-y-3 bg-surface p-4">
      <div className="flex items-center gap-3">
        <Button
          variant={voice.on ? "plain" : "primary"} onClick={voice.toggle} disabled={!available || voice.starting}
          aria-pressed={voice.on} title={provider && PRIVACY[provider]}
        >
          {voice.on ? "Turn voice off" : "Talk to it"}
        </Button>
        <p role="status" className="flex min-w-0 items-center gap-2 text-sm text-muted">
          <span
            aria-hidden
            className={`size-2 shrink-0 rounded-full ${voice.on && !waitingForKey ? (activity === "hearing" ? "bg-good" : "bg-accent") : "bg-line"}`}
          />
          {status}
        </p>
      </div>
      <fieldset className="flex gap-4 text-sm">
        <legend className="sr-only">Microphone mode</legend>
        {(["continuous", "push_to_talk"] as const).map((mode) => (
          <label key={mode} className="flex items-center gap-1.5">
            <input
              type="radio" name="voice-mode" className="accent-accent" checked={voice.mode === mode}
              onChange={() => voice.setMode(mode)}
            />
            {mode === "continuous" ? "Always listening" : "Push to talk"}
          </label>
        ))}
      </fieldset>
      {voice.on && push && (
        <Button
          className={`w-full select-none ${voice.held ? "bg-inset" : ""}`}
          onPointerDown={(event) => {
            event.currentTarget.setPointerCapture(event.pointerId);
            voice.hold(true);
          }}
          onPointerUp={() => voice.hold(false)} onPointerCancel={() => voice.hold(false)}
        >
          {voice.held ? "Release when done" : "Hold here or hold Space"}
        </Button>
      )}
      {problem && <p role="alert" className="text-sm text-bad">{problem}</p>}
    </section>
  );
}

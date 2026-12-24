"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { OperatorClient, type Frame, type Snapshot } from "./client";
import type { VoiceMode } from "./types";
import { createVoice, type VoiceIo } from "./voice";

export const ClientContext = createContext<OperatorClient | null>(null);

export function useClient(): OperatorClient {
  const client = useContext(ClientContext);
  if (!client) throw new Error("ClientContext is missing");
  return client;
}

export function useSnapshot(client: OperatorClient): Snapshot {
  return useSyncExternalStore(client.subscribe, client.getSnapshot, OperatorClient.serverSnapshot);
}

export function useFrame(client: OperatorClient): Frame | null {
  return useSyncExternalStore(client.subscribeFrame, client.getFrame, () => null);
}

export interface VoiceControls {
  on: boolean;
  starting: boolean;
  error: string;
  mode: VoiceMode;
  held: boolean;
  setMode: (mode: VoiceMode) => void;
  toggle: () => void;
  hold: (open: boolean) => void;
}

export function useVoice(client: OperatorClient, { connection, config }: Snapshot): VoiceControls {
  const io = useRef<VoiceIo | null>(null);
  const [phase, setPhase] = useState<"off" | "starting" | "on">("off");
  const [error, setError] = useState("");
  const [mode, setMode] = useState<VoiceMode>("continuous");
  const [held, setHeld] = useState(false);

  const stop = useCallback(() => {
    io.current?.stop();
    io.current = null;
    setPhase("off");
    setHeld(false);
  }, []);

  const begin = async (chosen: VoiceMode) => {
    if (!config) return;
    setError("");
    setPhase("starting");
    const voice = createVoice(config.voice_provider, chosen, client, (message) => {
      setError(message);
      client.send({ type: "voice.stop" });
      stop();
    });
    io.current = voice;
    // The server session comes first, so no early words are lost.
    client.send({ type: "voice.start", mode: chosen });
    try {
      await voice.start();
      setPhase("on");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Voice could not start.");
      client.send({ type: "voice.stop" });
      stop();
    }
  };

  const end = () => {
    client.send({ type: "voice.stop" });
    stop();
  };

  // The server ends voice when the connection drops, so the microphone must not stay open.
  useEffect(
    () => client.subscribe(() => {
      if (io.current && client.getSnapshot().connection !== "live") stop();
    }),
    [client, stop],
  );
  useEffect(() => () => io.current?.stop(), []);

  return {
    on: phase === "on",
    starting: phase === "starting",
    error,
    mode,
    held,
    setMode: (next) => {
      setMode(next);
      if (phase !== "on") return;
      end();
      void begin(next);
    },
    toggle: () => {
      if (phase === "on") end();
      else if (phase === "off" && connection === "live") void begin(mode);
    },
    hold: (open) => {
      if (phase !== "on" || mode !== "push_to_talk") return;
      setHeld(open);
      io.current?.hold(open);
    },
  };
}

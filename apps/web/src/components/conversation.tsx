"use client";

import { useEffect, useRef } from "react";
import type { Message } from "@/lib/view";

const EXAMPLES = [
  "Go to https://example.com; read the page",
  "Go to https://en.wikipedia.org; search for \"web browser\"; read the page",
];

export function Conversation({
  messages, heard, rulesOnly, onExample,
}: { messages: Message[]; heard: string; rulesOnly: boolean; onExample: (text: string) => void }) {
  const end = useRef<HTMLDivElement>(null);
  // Braces matter in these effects: some DOM methods return a promise, which is not a clean-up.
  useEffect(() => {
    void end.current?.scrollIntoView({ block: "nearest" });
  }, [messages, heard]);

  if (!messages.length && !heard) {
    return (
      <div className="space-y-3 px-4 py-3 text-sm">
        <p>Say or type what you want done in the browser. You can change your mind while it works.</p>
        {rulesOnly && (
          <p className="text-muted">
            No language model is set up, so it follows direct instructions only: go to, search for, click, fill, choose,
            read. Separate steps with a semicolon.
          </p>
        )}
        <ul className="space-y-2">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button
                type="button" onClick={() => onExample(example)}
                className="w-full rounded-md border border-line px-3 py-2 text-left hover:bg-inset"
              >
                {example}
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <ol aria-live="polite" className="space-y-3 px-4 py-3 text-sm">
      {messages.map(({ id, role, text, spoken }) => (
        <li key={id} className={role === "user" ? "ml-6 rounded-md bg-inset px-3 py-2" : "pr-6"}>
          <span className="sr-only">{role === "user" ? "You" : "OperatorX"}{spoken ? ", spoken" : ""}: </span>
          <span className="break-words">{text}</span>
        </li>
      ))}
      {heard && <li className="ml-6 rounded-md bg-inset px-3 py-2 text-muted" aria-hidden>{heard}…</li>}
      <li aria-hidden><div ref={end} /></li>
    </ol>
  );
}

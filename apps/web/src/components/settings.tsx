"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useClient } from "@/lib/hooks";
import type { Memory, Profiles } from "@/lib/types";
import { Button, inputClass } from "./ui";

/** Run a request and keep its error next to the control that caused it. */
function useAction() {
  const [error, setError] = useState("");
  const run = async (work: () => Promise<unknown>) => {
    try {
      await work();
      setError("");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "The request failed.");
    }
  };
  return { error, run };
}

function Section({ title, about, error, children }: { title: string; about: string; error: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="space-y-3 border-t border-line py-5">
      <div>
        <h3 className="font-semibold">{title}</h3>
        <p className="mt-0.5 text-sm text-muted">{about}</p>
      </div>
      {children}
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
    </section>
  );
}

function values(event: FormEvent<HTMLFormElement>): Record<string, string> {
  event.preventDefault();
  const entries = [...new FormData(event.currentTarget)];
  return Object.fromEntries(entries.map(([key, value]) => [key, typeof value === "string" ? value : ""]));
}

function Secrets({ session }: { session: string }) {
  const client = useClient();
  const { error, run } = useAction();
  const [added, setAdded] = useState<{ name: string; domain: string }[]>([]);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    const form = event.currentTarget;
    const secret = values(event) as { name: string; value: string; domain: string };
    void run(async () => {
      await client.request("POST", `/sessions/${session}/secrets`, secret);
      setAdded((all) => [...all.filter(({ name }) => name !== secret.name), { name: secret.name, domain: secret.domain }]);
      form.reset();
    });
  };
  return (
    <Section
      title="Passwords and codes" error={error}
      about="The agent can type these on one site only. The model never sees them, and they are forgotten when the server stops."
    >
      {added.map(({ name, domain }) => (
        <p key={name} className="text-sm">
          Refer to it as <code className="rounded bg-inset px-1.5 py-0.5 font-mono text-[13px]">{`{{secret:${name}}}`}</code> on {domain}
        </p>
      ))}
      <form onSubmit={submit} className="grid gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]" autoComplete="off">
        <input name="name" required aria-label="Name" placeholder="Name, such as shop" className={inputClass} />
        <input name="domain" required aria-label="Site" placeholder="Site, such as shop.com" className={inputClass} />
        <input name="value" type="password" required aria-label="Secret value" placeholder="Secret" autoComplete="new-password" className={inputClass} />
        <Button type="submit">Add</Button>
      </form>
    </Section>
  );
}

function Files({ session }: { session: string }) {
  const client = useClient();
  const { error, run } = useAction();
  const [names, setNames] = useState<string[]>([]);
  return (
    <Section title="Files it may upload" error={error} about="Only files you add here can be sent to a website, and it asks before each upload.">
      {names.length > 0 && <p className="text-sm">{names.join(", ")}</p>}
      <input
        type="file" aria-label="Add a file" className="block w-full text-sm file:mr-3 file:min-h-9 file:rounded-md file:border file:border-line file:bg-surface file:px-3"
        onChange={(event) => {
          const input = event.currentTarget;
          const file = input.files?.[0];
          if (!file) return;
          const form = new FormData();
          form.append("file", file);
          void run(async () => {
            const { name } = await client.request<{ name: string }>("POST", `/sessions/${session}/files`, form);
            setNames((all) => [...all, name]);
            input.value = "";
          });
        }}
      />
    </Section>
  );
}

function Remembered() {
  const client = useClient();
  const { error, run } = useAction();
  const [memory, setMemory] = useState<Memory | null>(null);
  const load = async () => setMemory(await client.request<Memory>("GET", "/memory"));
  useEffect(() => {
    let open = true;
    client.request<Memory>("GET", "/memory").then((found) => open && setMemory(found), () => {});
    return () => void (open = false);
  }, [client]);

  const add = (event: FormEvent<HTMLFormElement>) => {
    const form = event.currentTarget;
    const { key = "", value } = values(event);
    void run(async () => {
      await client.request("PUT", `/memory/preferences/${encodeURIComponent(key)}`, { value });
      await load();
      form.reset();
    });
  };
  return (
    <Section title="Memory" error={error} about="Your preferences and a short record of past tasks. It never stores page content here.">
      <ul className="space-y-1 text-sm">
        {memory?.preferences.map(({ key, value }) => (
          <li key={key} className="flex items-center justify-between gap-3">
            <span className="break-words"><span className="text-muted">{key}:</span> {value}</span>
            <Button
              aria-label={`Forget ${key}`}
              onClick={() => void run(async () => {
                await client.request("DELETE", `/memory/preferences/${encodeURIComponent(key)}`);
                await load();
              })}
            >
              Forget
            </Button>
          </li>
        ))}
      </ul>
      <form onSubmit={add} className="grid gap-2 sm:grid-cols-[1fr_2fr_auto]">
        <input name="key" required aria-label="Preference name" placeholder="Name, such as city" className={inputClass} />
        <input name="value" required aria-label="Preference value" placeholder="Value" className={inputClass} />
        <Button type="submit">Remember</Button>
      </form>
      {memory && memory.episodes.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer">Past tasks ({memory.episodes.length})</summary>
          <ul className="mt-2 max-h-48 space-y-1 overflow-y-auto text-muted">
            {memory.episodes.map((episode) => <li key={episode.task_id} className="break-words">{episode.goal} ({episode.status})</li>)}
          </ul>
        </details>
      )}
      <Button
        variant="danger"
        onClick={() => {
          if (!confirm("Forget all preferences and past tasks? This cannot be undone.")) return;
          void run(async () => {
            await client.request("DELETE", "/memory");
            await load();
          });
        }}
      >
        Forget everything
      </Button>
    </Section>
  );
}

function Session({ profile, onDone }: { profile: string | null; onDone: () => void }) {
  const client = useClient();
  const { error, run } = useAction();
  const [profiles, setProfiles] = useState<Profiles | null>(null);
  useEffect(() => {
    let open = true;
    client.request<Profiles>("GET", "/browser-profiles").then((found) => open && setProfiles(found), () => {});
    return () => void (open = false);
  }, [client]);

  const begin = (event: FormEvent<HTMLFormElement>) => {
    const { profile: name } = values(event);
    if (!confirm("Start over? The current task stops and its history is deleted.")) return;
    void run(async () => {
      await client.newSession(name || null);
      onDone();
    });
  };
  return (
    <Section
      title="Session" error={error}
      about={profile ? `Sign-ins from this session are saved, encrypted, as “${profile}”.` : "Sign-ins from this session are not saved."}
    >
      <form onSubmit={begin} className="flex flex-wrap gap-2">
        {profiles?.available && (
          <input
            name="profile" list="profiles" pattern="[A-Za-z0-9][\w.\-]{0,59}" aria-label="Save sign-ins as"
            placeholder="Save sign-ins as (optional)" className={`${inputClass} flex-1`}
          />
        )}
        <datalist id="profiles">{profiles?.profiles.map(({ name }) => <option key={name} value={name} />)}</datalist>
        <Button type="submit">Start a new session</Button>
      </form>
      {profiles && !profiles.available && (
        <p className="text-sm text-muted">To keep sign-ins between sessions, set OPERATORX_ENCRYPTION_KEY on the server.</p>
      )}
      <ul className="space-y-1 text-sm">
        {profiles?.profiles.map(({ name }) => (
          <li key={name} className="flex items-center justify-between gap-3">
            {name}
            <Button
              aria-label={`Delete saved sign-ins ${name}`}
              onClick={() => void run(async () => {
                await client.request("DELETE", `/browser-profiles/${encodeURIComponent(name)}`);
                setProfiles((all) => all && { ...all, profiles: all.profiles.filter((saved) => saved.name !== name) });
              })}
            >
              Delete
            </Button>
          </li>
        ))}
      </ul>
    </Section>
  );
}

export function SettingsDialog({
  session, profile, onClose,
}: { session: string; profile: string | null; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog} onClose={onClose} aria-labelledby="settings-title"
      onClick={(event) => event.target === dialog.current && dialog.current.close()}
      className="m-auto max-h-[88dvh] w-[min(42rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-line bg-surface p-0 text-ink backdrop:bg-black/50"
    >
      <div className="px-6 pt-4 pb-2">
        <div className="flex items-center justify-between pb-4">
          <h2 id="settings-title" className="text-lg font-semibold">Access and memory</h2>
          <Button onClick={() => dialog.current?.close()}>Close</Button>
        </div>
        <Secrets session={session} />
        <Files session={session} />
        <Remembered />
        <Session profile={profile} onDone={() => dialog.current?.close()} />
      </div>
    </dialog>
  );
}

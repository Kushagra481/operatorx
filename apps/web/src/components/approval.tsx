"use client";

import { useEffect, useRef, useState } from "react";
import { useClient } from "@/lib/hooks";
import type { Approval } from "@/lib/types";
import { Button } from "./ui";

/** Not modal on purpose: Stop and Emergency stop stay reachable while a decision is pending. */
export function ApprovalDialog({ approval }: { approval: Approval }) {
  const client = useClient();
  const title = useRef<HTMLHeadingElement>(null);
  const [sending, setSending] = useState(false);
  // Focus the title, not a button, so a stray Enter cannot approve anything.
  useEffect(() => {
    title.current?.focus();
  }, []);

  const decide = async (decision: "approve" | "reject") => {
    setSending(true);
    await client.command("approve", { approval_id: approval.id, decision });
    setSending(false);
  };
  const values = Object.entries(approval.values);

  return (
    <div
      role="alertdialog" aria-labelledby="approval-title" aria-describedby="approval-reason"
      className="absolute inset-x-3 bottom-3 mx-auto flex max-h-[calc(100%-1.5rem)] max-w-xl flex-col rounded-lg border border-attention bg-attention-soft p-4 shadow-lg"
    >
      <h2 id="approval-title" ref={title} tabIndex={-1} className="text-base font-semibold outline-none">
        {approval.summary}?
      </h2>
      <p id="approval-reason" className="mt-1 text-sm">
        On <strong className="font-semibold">{approval.site}</strong>
        {approval.account && <> as {approval.account}</>}. It asks because {approval.reason}.
      </p>
      {values.length > 0 && (
        <dl className="mt-3 grid min-h-0 grid-cols-[auto_1fr] gap-x-4 gap-y-1 overflow-y-auto border-t border-attention/40 pt-3 text-sm">
          {values.map(([field, value]) => (
            <div key={field} className="contents">
              <dt className="text-muted">{field}</dt>
              <dd className="break-words whitespace-pre-wrap">{value || "(empty)"}</dd>
            </div>
          ))}
        </dl>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={sending} onClick={() => void decide("approve")}>Approve once</Button>
        <Button disabled={sending} onClick={() => void decide("reject")}>Reject</Button>
        <p className="text-sm text-muted">Or say what to change.</p>
      </div>
    </div>
  );
}

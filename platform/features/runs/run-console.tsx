"use client";

/**
 * The stream as a terminal: every record, one line each, newest at the bottom.
 * The feed is for reading decisions; this is for watching the run breathe.
 */
import { useEffect, useRef } from "react";
import type { StreamRecord } from "@/lib/api";
import { is, payload } from "./stream-model";

const SHOWN = 200;

export function describe(record: StreamRecord): string {
  if (is(record, "action")) {
    const turn = payload(record);
    const rejected = turn.rejections.length ? "  [rejected]" : "";
    return `${turn.agent_id} → ${turn.proposal.action}${rejected}`;
  }
  if (is(record, "event") || is(record, "belief_changed")) return payload(record).summary;
  if (is(record, "round_started")) return `${payload(record).selections.length} agents scheduled`;
  if (is(record, "round_done")) {
    const usage = payload(record).usage_round;
    return `round closed · ${usage.input_tokens + usage.output_tokens} tokens · ${usage.calls} calls`;
  }
  if (is(record, "run_done")) return `run ${payload(record).status}`;
  if (is(record, "error")) return payload(record).reason;
  return "metrics updated";
}

export function RunConsole({ records, status }: { records: readonly StreamRecord[]; status: string }) {
  const end = useRef<HTMLDivElement>(null);
  const shown = records.slice(-SHOWN);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "nearest" });
  }, [records.length]);

  return (
    <section
      className="flex h-full min-h-80 flex-col overflow-hidden rounded-lg border bg-[var(--console)] text-[var(--console-foreground)]"
      aria-label="Run console"
    >
      <header className="flex items-center justify-between border-b border-white/10 px-4 py-2.5">
        <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-70">Console</span>
        <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-70">{status}</span>
      </header>
      <div className="flex-1 overflow-y-auto px-4 py-3 font-mono text-[11px] leading-5">
        {shown.length === 0 ? <p className="opacity-50">Waiting for the first record…</p> : null}
        {shown.map((record, index) => (
          <p key={`${records.length - shown.length + index}`} className="flex gap-3">
            <span className="shrink-0 opacity-40">R{String(record.round_number).padStart(3, "0")}</span>
            <span
              className={
                record.kind === "error"
                  ? "w-24 shrink-0 text-[var(--graph-2)]"
                  : record.kind === "action"
                    ? "w-24 shrink-0 text-[var(--graph-1)]"
                    : "w-24 shrink-0 opacity-60"
              }
            >
              {record.kind}
            </span>
            <span className="min-w-0 break-words">{describe(record)}</span>
          </p>
        ))}
        <div ref={end} />
      </div>
    </section>
  );
}

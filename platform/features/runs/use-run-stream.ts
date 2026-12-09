"use client";

/**
 * The one `EventSource` for a run (PRD 12.2). Mount it once per run page and pass
 * its records down; every feed, chart and badge reads the same list.
 *
 * Backfill and reconnect are the server's protocol, not code here: the first
 * connection carries no cursor, so the server replays the run from its first
 * record; after a drop the browser reconnects by itself and sends the last `id`
 * as `Last-Event-ID`, and the server resumes after it. Sequences are still
 * de-duplicated, because a frame can arrive twice around a reconnect.
 */
import { useEffect, useState } from "react";
import { api, type StreamKind, type StreamRecord } from "@/lib/api";

export type StreamStatus =
  /** Opening, or replaying history. */
  | "connecting"
  | "live"
  /** Dropped; the browser is retrying with Last-Event-ID. */
  | "reconnecting"
  /** `run_done` received: the run will not produce more records. */
  | "done"
  /** The server refused or ended the stream without `run_done`. */
  | "closed";

const KINDS: readonly StreamKind[] = [
  "round_started",
  "action",
  "event",
  "belief_changed",
  "metrics",
  "round_done",
  "run_done",
  "error",
];

/** Frames arrive in bursts during backfill; render them in batches, not one by one. */
const FLUSH_MS = 50;

export function useRunStream(runId: string): { records: StreamRecord[]; status: StreamStatus } {
  const [records, setRecords] = useState<StreamRecord[]>([]);
  const [status, setStatus] = useState<StreamStatus>("connecting");

  useEffect(() => {
    const seen = new Set<number>();
    let buffer: StreamRecord[] = [];
    let timer: ReturnType<typeof setTimeout> | null = null;
    let finished = false;

    const flush = () => {
      timer = null;
      const batch = buffer;
      buffer = [];
      if (batch.length > 0) setRecords((current) => [...current, ...batch]);
    };

    const source = new EventSource(api.runStreamUrl(runId));

    const onRecord = (message: MessageEvent<string>) => {
      const record = JSON.parse(message.data) as StreamRecord;
      if (seen.has(record.sequence)) return;
      seen.add(record.sequence);
      buffer.push(record);
      // setTimeout rather than requestAnimationFrame: a background tab still drains.
      timer ??= setTimeout(flush, FLUSH_MS);
      if (record.kind === "run_done") {
        // The server closes after run_done; closing here stops the browser from
        // reconnecting only to be told (204) that nothing follows.
        finished = true;
        source.close();
        setStatus("done");
      }
    };
    for (const kind of KINDS) source.addEventListener(kind, onRecord);
    source.onopen = () => setStatus("live");
    source.onerror = () => {
      if (finished) return;
      setStatus(source.readyState === EventSource.CLOSED ? "closed" : "reconnecting");
    };

    return () => {
      source.close();
      if (timer) clearTimeout(timer);
    };
  }, [runId]);

  return { records, status };
}

/**
 * Pure derivations over a run's stream records. Nothing here fetches or renders:
 * the hook collects records, these functions turn them into what the feed and
 * charts show, so the arithmetic can be read on its own.
 */
import type { StreamKind, StreamPayloads, StreamRecord } from "@/lib/api";

/** Narrow a record's `data` by its kind; the server writes one shape per kind. */
export function payload<K extends StreamKind>(
  record: StreamRecord & { kind: K },
): StreamPayloads[K] {
  return record.data as StreamPayloads[K];
}

export function is<K extends StreamKind>(
  record: StreamRecord,
  kind: K,
): record is StreamRecord & { kind: K } {
  return record.kind === kind;
}

/** Kinds that are rows in the feed; the rest are bookkeeping shown elsewhere. */
const FEED_KINDS: ReadonlySet<StreamKind> = new Set(["action", "event", "belief_changed", "error"]);

export type FeedGroup = { round: number; scheduled: number | null; count: number };

/**
 * Feed rows and their round groups, in stream order. Groups are contiguous runs
 * of one round (what `GroupedVirtuoso` needs); a round seen again later gets a
 * second header rather than reordering the stream.
 */
export function feed(records: readonly StreamRecord[]): {
  rows: StreamRecord[];
  groups: FeedGroup[];
} {
  const scheduled = new Map<number, number>();
  for (const record of records) {
    if (is(record, "round_started")) {
      scheduled.set(record.round_number, payload(record).selections.length);
    }
  }
  const rows: StreamRecord[] = [];
  const groups: FeedGroup[] = [];
  for (const record of records) {
    if (!FEED_KINDS.has(record.kind)) continue;
    const last = groups.at(-1);
    if (last && last.round === record.round_number) last.count += 1;
    else
      groups.push({
        round: record.round_number,
        scheduled: scheduled.get(record.round_number) ?? null,
        count: 1,
      });
    rows.push(record);
  }
  return { rows, groups };
}

export function isRejection(record: StreamRecord): boolean {
  return is(record, "event") && payload(record).payload?.event_type === "rejected_action";
}

export type RoundPoint = {
  round: number;
  accepted: number;
  rejected: number;
  failed: number;
  events: number;
  beliefs: number;
  rejections: number;
};

/**
 * One point per round that has metrics. Belief changes and rejected attempts are
 * counted from their own records, so the timeline's markers point at evidence a
 * reader can find in the feed, not at a derived total.
 */
export function rounds(records: readonly StreamRecord[]): RoundPoint[] {
  const points = new Map<number, RoundPoint>();
  const at = (round: number): RoundPoint => {
    let point = points.get(round);
    if (!point) {
      point = { round, accepted: 0, rejected: 0, failed: 0, events: 0, beliefs: 0, rejections: 0 };
      points.set(round, point);
    }
    return point;
  };
  const measured = new Set<number>();
  for (const record of records) {
    if (is(record, "metrics")) {
      const metrics = payload(record);
      const point = at(record.round_number);
      point.accepted = metrics.round_accepted;
      point.rejected = metrics.round_rejected;
      point.failed = metrics.round_failed_turns;
      measured.add(record.round_number);
    } else if (is(record, "belief_changed")) {
      at(record.round_number).beliefs += 1;
    } else if (isRejection(record)) {
      at(record.round_number).rejections += 1;
    } else if (is(record, "event")) {
      at(record.round_number).events += 1;
    }
  }
  // A round without metrics has not been resolved yet; plotting it would show zeros
  // that are really "unknown".
  return [...points.values()]
    .filter((point) => measured.has(point.round))
    .sort((a, b) => a.round - b.round);
}

/** The latest round boundary: refetch keys use it so status and cost follow the run. */
export function tick(records: readonly StreamRecord[]): number {
  for (let index = records.length - 1; index >= 0; index -= 1) {
    const kind = records[index].kind;
    if (kind === "round_done" || kind === "run_done" || kind === "error") {
      return records[index].sequence;
    }
  }
  return 0;
}

/** Running token usage, as of the last committed round. */
export function usage(records: readonly StreamRecord[]): StreamPayloads["round_done"]["usage_total"] | null {
  for (let index = records.length - 1; index >= 0; index -= 1) {
    const record = records[index];
    if (is(record, "round_done")) return payload(record).usage_total;
  }
  return null;
}

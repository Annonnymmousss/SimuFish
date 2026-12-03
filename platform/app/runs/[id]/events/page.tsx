"use client";

import { use } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export default function EventPage({ params, searchParams }: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ event_id?: string | string[] }>;
}) {
  const { id } = use(params);
  const { event_id: eventId } = use(searchParams);
  return <EventView id={id} eventId={typeof eventId === "string" ? eventId : ""} />;
}

function EventView({ id, eventId }: { id: string; eventId: string }) {
  const event = useQuery({
    queryKey: ["run-event", id, eventId],
    queryFn: () => api.getRunEvent(id, eventId),
    enabled: Boolean(eventId),
    retry: false,
  });
  return (
    <div className="space-y-5">
      <Link className="underline" href={`/runs/${encodeURIComponent(id)}`}>Run configuration</Link>
      <h1 className="text-2xl font-semibold">Cited event</h1>
      <p className="break-all text-sm">Run: {id}</p>
      {!eventId ? <p role="alert">Choose one event ID to inspect.</p> : null}
      {eventId && event.isPending ? <p role="status">Loading committed event…</p> : null}
      {event.error ? <p role="alert">{event.error.message}</p> : null}
      {event.data ? (
        <article className="space-y-3 rounded border p-4" aria-label="Committed event">
          <p className="break-all font-mono text-sm">[e:{event.data.id}]</p>
          <p>Round {event.data.round} · {event.data.actor_id} · {event.data.visibility}</p>
          <p>{event.data.summary}</p>
          <details>
            <summary className="cursor-pointer">Recorded event data</summary>
            <pre className="mt-3 max-h-96 overflow-auto text-xs">{JSON.stringify(event.data.payload, null, 2)}</pre>
          </details>
          <p className="text-muted-foreground text-sm">
            This is the committed record. A citation alone does not establish that a report claim is supported.
          </p>
        </article>
      ) : null}
    </div>
  );
}

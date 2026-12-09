"use client";

/**
 * Retrieval-weight sliders over a live preview: the agent's own retrieval path,
 * re-run with the chosen weights, ranked beside what its default weights return.
 * Read-only on the server: a preview records no access and decays nothing.
 */
import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { api, type AgentInspection, type RetrievalWeights } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

const TERMS: { key: keyof RetrievalWeights; label: string; hint: string }[] = [
  { key: "relevance", label: "Relevance", hint: "match to the query, rescaled within the candidates" },
  { key: "recency", label: "Recency", hint: "rounds since the memory was written" },
  { key: "importance", label: "Importance", hint: "scored when written, times decay" },
  { key: "social", label: "Social", hint: "trust in the memory's source" },
  { key: "redundancy", label: "Redundancy", hint: "subtracted: higher means more diverse results" },
];

const ROUND = (value: number) => Math.round(value * 100) / 100;

function usePreview(
  runId: string,
  agent: string,
  query: string,
  asOf: number,
  weights: RetrievalWeights,
  enabled: boolean,
) {
  const body = { query, as_of_round: asOf, weights, limit: 8 };
  return useQuery({
    queryKey: queryKeys.retrievalPreview(runId, agent, body),
    queryFn: ({ signal }) => api.previewRetrieval(runId, agent, body, signal),
    enabled: enabled && query.length > 0,
    placeholderData: keepPreviousData,
    staleTime: Infinity,
  });
}

export function RetrievalPreviewPanel({
  runId,
  inspection,
}: {
  runId: string;
  inspection: AgentInspection;
}) {
  const agent = inspection.profile.agent_id;
  const defaults = inspection.weights as RetrievalWeights;
  const [draft, setDraft] = useState(inspection.profile.goals[0] ?? "What matters most right now?");
  const [asOfDraft, setAsOfDraft] = useState(String(inspection.final_round));
  const [query, setQuery] = useState(draft);
  const [asOf, setAsOf] = useState(inspection.final_round);
  // `live` follows the thumbs; `committed` is what the preview runs with, set on release.
  const [live, setLive] = useState<RetrievalWeights>(defaults);
  const [committed, setCommitted] = useState<RetrievalWeights>(defaults);
  const ranks = committed.relevance + committed.recency + committed.importance + committed.social;
  const valid = ranks > 0;

  const baseline = usePreview(runId, agent, query, asOf, defaults, true);
  const current = usePreview(runId, agent, query, asOf, committed, valid);
  const before = new Map(baseline.data?.hits.map((hit, index) => [hit.memory.id, index]) ?? []);
  const changed = TERMS.some(({ key }) => committed[key] !== defaults[key]);

  return (
    <div className="space-y-4">
      {inspection.retrieval === "degraded_recency" ? (
        <p role="status" className="rounded-md border p-3 text-xs">
          No embedding model is loaded, so retrieval falls back to recency order and the weights
          change nothing. Start the API with embeddings enabled to see them work.
        </p>
      ) : null}

      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          setQuery(draft.trim());
          const round = Math.min(Math.max(Number(asOfDraft) || 0, 0), inspection.final_round);
          setAsOf(round);
          setAsOfDraft(String(round));
        }}
      >
        <label className="min-w-0 flex-1 space-y-1 text-xs">
          <span className="text-muted-foreground">Query</span>
          <Input
            aria-label="Preview query"
            value={draft}
            maxLength={2000}
            onChange={(event) => setDraft(event.target.value)}
          />
        </label>
        <label className="w-24 space-y-1 text-xs">
          <span className="text-muted-foreground">As of round</span>
          <Input
            aria-label="Preview round"
            type="number"
            min={0}
            max={inspection.final_round}
            value={asOfDraft}
            onChange={(event) => setAsOfDraft(event.target.value)}
          />
        </label>
        <Button type="submit" size="sm" disabled={draft.trim().length === 0}>
          Retrieve
        </Button>
      </form>

      <div className="grid gap-3 sm:grid-cols-2">
        {TERMS.map(({ key, label, hint }) => (
          // A <label> around the slider names its range input: Base UI puts an
          // aria-label on the root group only, which leaves the input itself unnamed.
          <label key={key} className="block space-y-1.5">
            <div className="flex items-baseline justify-between text-xs">
              <span title={hint}>{label} weight</span>
              <span className="font-mono">
                {live[key].toFixed(2)}
                {live[key] !== defaults[key] ? (
                  <span className="text-muted-foreground"> (agent {defaults[key].toFixed(2)})</span>
                ) : null}
              </span>
            </div>
            <Slider
              min={0}
              max={1}
              step={0.01}
              value={[live[key]]}
              onValueChange={(value) =>
                setLive((weights) => ({ ...weights, [key]: ROUND(Array.isArray(value) ? value[0] : value) }))
              }
              onValueCommitted={(value) =>
                setCommitted((weights) => ({
                  ...weights,
                  [key]: ROUND(Array.isArray(value) ? value[0] : value),
                }))
              }
            />
          </label>
        ))}
      </div>
      <div className="flex items-center justify-between text-xs">
        <span className="text-muted-foreground">
          Sliders start at this agent&apos;s own weights (its traits, after the run&apos;s persona
          controls). Ranks are compared with those.
        </span>
        <Button
          size="xs"
          variant="outline"
          disabled={!changed}
          onClick={() => {
            setLive(defaults);
            setCommitted(defaults);
          }}
        >
          Reset
        </Button>
      </div>

      {!valid ? (
        <p role="alert" className="text-destructive text-xs">
          Relevance, recency, importance and social are all zero, so every memory would score
          alike. Raise at least one.
        </p>
      ) : current.error ? (
        <p role="alert" className="text-destructive text-xs">
          {current.error instanceof Error ? current.error.message : "Preview failed."}
        </p>
      ) : (
        <ol className="space-y-2" aria-label="Preview results" aria-busy={current.isFetching}>
          {current.data?.hits.length === 0 ? (
            <li className="text-muted-foreground text-xs">
              Nothing this agent remembered by round {asOf} matches.
            </li>
          ) : null}
          {current.data?.hits.map((hit, index) => {
            const previous = before.get(hit.memory.id);
            return (
              <li key={hit.memory.id} className="rounded-md border p-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono font-semibold">#{index + 1}</span>
                  <RankShift previous={previous} index={index} />
                  <Badge variant="outline">{hit.memory.kind}</Badge>
                  <span className="text-muted-foreground">round {hit.memory.round}</span>
                  <span className="ml-auto font-mono">{hit.score.toFixed(3)}</span>
                </div>
                <p className="mt-1">{hit.memory.text}</p>
                <Components parts={hit.components} />
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

function RankShift({ previous, index }: { previous: number | undefined; index: number }) {
  if (previous === undefined) return <Badge variant="secondary">new</Badge>;
  if (previous === index) return <span className="text-muted-foreground">=</span>;
  const up = previous > index;
  return (
    <span className={up ? "text-emerald-600 dark:text-emerald-400" : "text-destructive"} title="Rank change from the agent's own weights">
      {up ? "▲" : "▼"}
      {Math.abs(previous - index)}
    </span>
  );
}

/** Two decimals, except small non-zero values (RRF scores are ~0.016), which
 * two decimals would print as a misleading 0.00. */
function format(value: number) {
  return value !== 0 && Math.abs(value) < 0.01 ? value.toPrecision(2) : value.toFixed(2);
}

/** A retrieved memory's score parts, as the retriever reported them. */
export function Components({ parts }: { parts: Record<string, number> | undefined }) {
  const entries = Object.entries(parts ?? {});
  if (entries.length === 0) return null;
  return (
    <p className="text-muted-foreground mt-1 flex flex-wrap gap-x-3 font-mono text-[11px]">
      {entries.map(([name, value]) => (
        <span key={name}>
          {name.replaceAll("_", " ")} {format(value)}
        </span>
      ))}
    </p>
  );
}

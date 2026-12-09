"use client";

/**
 * Interview one agent as it was at a chosen round, through assistant-ui (no
 * custom chat). Each question goes to the interrogation endpoint on its own;
 * the agent answers only from memories it held by then, citing them as
 * `[m:<uuid>]`, which render as buttons that open the memory itself.
 */
import Link from "next/link";
import { use, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  ErrorPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAuiState,
  useLocalRuntime,
  type ChatModelAdapter,
  type TextMessagePartProps,
} from "@assistant-ui/react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type AgentMemory, type AgentReply } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

const CITATION = /(\[m:[0-9a-f-]{36}\])/g;

type Meta = { abstained: boolean; citations: AgentReply["citations"]; retrieval: string };

export default function AgentPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string; agent: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id, agent } = use(params);
  const linked = use(searchParams).round;
  const requested = typeof linked === "string" && /^\d+$/.test(linked) ? Number(linked) : null;
  const run = useQuery({ queryKey: queryKeys.run(id), queryFn: () => api.getRun(id) });
  const [draft, setDraft] = useState<string | null>(null);
  const [chosen, setChosen] = useState<number | null>(null);
  if (run.error) return <p role="alert" className="text-destructive text-sm">{run.error.message}</p>;
  if (!run.data) return <Skeleton className="h-96 w-full" />;
  const final = Math.max(0, ...run.data.trace.map((r) => r.snapshot.result.round_number));
  // A link from a report claim opens the interview at that claim's round.
  const horizon = chosen ?? (requested !== null && requested <= final ? requested : null);
  const round = draft ?? String(horizon ?? final);

  return (
    <div className="max-w-3xl space-y-4">
      <Link href={`/runs/${encodeURIComponent(id)}`} className="text-muted-foreground text-sm hover:underline">
        ← Run viewer
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">Interview {agent}</h1>
      <p className="text-muted-foreground text-sm">
        Answers come only from this agent&apos;s memories at the chosen round; it says so when it does not know. Each
        question is answered on its own, so earlier messages are not evidence.
      </p>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          setChosen(Number(round));
          setDraft(null);
        }}
      >
        <label className="text-sm">
          As of round (0–{final})
          <Input
            aria-label="As of round"
            type="number"
            min={0}
            max={final}
            required
            step={1}
            value={round}
            onChange={(e) => setDraft(e.target.value)}
            className="mt-1 w-28"
          />
        </label>
        <Button type="submit" variant={horizon === null ? "default" : "outline"}>
          {horizon === null ? "Start interview" : "Restart at this round"}
        </Button>
      </form>
      {horizon !== null && <Interview key={`${id}:${agent}:${horizon}`} id={id} agent={agent} round={horizon} />}
    </div>
  );
}

function Interview({ id, agent, round }: { id: string; agent: string; round: number }) {
  const [memory, setMemory] = useState<AgentMemory | null>(null);
  const [error, setError] = useState("");
  const adapter = useMemo<ChatModelAdapter>(
    () => ({
      async run({ messages, abortSignal }) {
        const question =
          messages.at(-1)?.content.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("\n") ?? "";
        const reply = await api.askAgent(id, agent, { question, as_of_round: round }, abortSignal);
        const custom: Meta = {
          abstained: reply.answer.abstained,
          citations: reply.citations ?? [],
          retrieval: reply.retrieval_mode,
        };
        return { content: [{ type: "text", text: reply.answer.text }], metadata: { custom } };
      },
    }),
    [id, agent, round],
  );
  const runtime = useLocalRuntime(adapter);

  async function open(memoryId: string, known: AgentReply["citations"]) {
    setError("");
    const cited = known?.find((m) => m.id === memoryId);
    if (cited) return setMemory(cited);
    setMemory(null);
    try {
      setMemory(await api.getAgentMemory(id, agent, memoryId, round));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load memory.");
    }
  }

  function CitationText({ text }: TextMessagePartProps) {
    const meta = useAuiState((s) => s.message.metadata.custom) as Partial<Meta> | undefined;
    return (
      <p className="leading-7 whitespace-pre-wrap">
        {text.split(CITATION).map((part, index) => {
          const match = part.match(/^\[m:([0-9a-f-]{36})\]$/);
          return match ? (
            <button
              key={index}
              type="button"
              title={match[1]}
              aria-label={`Open memory ${match[1]}`}
              className="mx-0.5 align-baseline"
              onClick={() => open(match[1], meta?.citations ?? [])}
            >
              <Badge variant="secondary" className="cursor-pointer font-mono">
                m:{match[1].slice(0, 8)}
              </Badge>
            </button>
          ) : (
            <span key={index}>{part}</span>
          );
        })}
      </p>
    );
  }

  function UserMessage() {
    return (
      <MessagePrimitive.Root className="bg-muted ml-auto w-fit max-w-[85%] rounded-lg px-3 py-2 text-sm">
        <MessagePrimitive.Parts />
      </MessagePrimitive.Root>
    );
  }

  function AssistantMessage() {
    const meta = useAuiState((s) => s.message.metadata.custom) as Partial<Meta> | undefined;
    return (
      <MessagePrimitive.Root className="space-y-2 rounded-lg border p-3 text-sm" data-testid="agent-answer">
        <p className="text-muted-foreground flex items-center gap-2 text-xs">
          {agent} · round {round}
          {meta?.abstained ? <Badge variant="outline">Abstained: not in its memories</Badge> : null}
          {meta?.retrieval && meta.retrieval !== "hybrid" ? <Badge variant="outline">{meta.retrieval}</Badge> : null}
        </p>
        <MessagePrimitive.Parts components={{ Text: CitationText }} />
        <MessagePrimitive.Error>
          <p role="alert" className="text-destructive">
            <ErrorPrimitive.Message />
          </p>
        </MessagePrimitive.Error>
      </MessagePrimitive.Root>
    );
  }

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root className="space-y-4">
        <ThreadPrimitive.Viewport className="max-h-[28rem] space-y-3 overflow-auto">
          <ThreadPrimitive.Empty>
            <p className="text-muted-foreground rounded-lg border border-dashed p-4 text-sm">
              Knowledge through round {round}. Ask what {agent} saw, did or believed; citations open the memory.
            </p>
          </ThreadPrimitive.Empty>
          <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage }} />
        </ThreadPrimitive.Viewport>
        <ComposerPrimitive.Root className="flex items-end gap-2">
          <ComposerPrimitive.Input
            aria-label="Question"
            placeholder="What do you remember?"
            maxLength={2000}
            className="border-input min-h-16 flex-1 rounded-lg border bg-transparent p-3 text-sm"
          />
          <ComposerPrimitive.Send asChild>
            <Button>Ask</Button>
          </ComposerPrimitive.Send>
        </ComposerPrimitive.Root>
      </ThreadPrimitive.Root>
      {error ? <p role="alert" className="text-destructive text-sm">{error}</p> : null}
      {memory ? (
        <section aria-label="Cited memory" className="space-y-1 rounded-lg border p-4 text-sm">
          <h2 className="flex items-center gap-2 font-medium">
            Memory from round {memory.round} <Badge variant="outline">{memory.kind}</Badge>
          </h2>
          <p className="text-muted-foreground font-mono text-xs break-all">{memory.id}</p>
          <p className="whitespace-pre-wrap">{memory.text}</p>
        </section>
      ) : null}
    </AssistantRuntimeProvider>
  );
}

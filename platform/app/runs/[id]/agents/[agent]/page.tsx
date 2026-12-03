"use client";

import { use, useMemo, useState } from "react";
import { AssistantRuntimeProvider, ComposerPrimitive, ErrorPrimitive, MessagePrimitive, ThreadPrimitive, useLocalRuntime, type TextMessagePartProps } from "@assistant-ui/react";
import { api, type AgentMemory } from "@/lib/api";

export default function AgentPage({ params }: { params: Promise<{ id: string; agent: string }> }) {
  const { id, agent } = use(params);
  const [round, setRound] = useState("0");
  const [horizon, setHorizon] = useState<number | null>(null);
  return <div className="space-y-4">
    <h1 className="text-2xl font-semibold">Interview {agent}</h1>
    <p className="text-sm text-muted-foreground">Answers use this agent’s memories at the selected round. Each question is answered independently; earlier chat messages are not evidence.</p>
    <form className="flex gap-3" onSubmit={e => { e.preventDefault(); setHorizon(Number(round)); }}>
      <label>As of round <input aria-label="As of round" type="number" min="0" required step="1" value={round} onChange={e => setRound(e.target.value)} className="w-24 rounded border p-2" /></label>
      <button className="rounded border px-3" type="submit">Start interview</button>
    </form>
    {horizon !== null && <Interview key={`${id}:${agent}:${horizon}`} id={id} agent={agent} round={horizon} />}
  </div>;
}

function Interview({ id, agent, round }: { id: string; agent: string; round: number }) {
  const [memory, setMemory] = useState<AgentMemory | null>(null);
  const [error, setError] = useState("");
  const adapter = useMemo(() => ({
    async run({ messages, abortSignal }: Parameters<import("@assistant-ui/react").ChatModelAdapter["run"]>[0]) {
      const question = messages.at(-1)?.content.filter(p => p.type === "text").map(p => p.text).join("\n") ?? "";
      const reply = await api.askAgent(id, agent, { question, as_of_round: round }, abortSignal);
      return { content: [{ type: "text" as const, text: reply.answer.text }] };
    },
  }), [id, agent, round]);
  const runtime = useLocalRuntime(adapter);
  function CitationText({ text }: TextMessagePartProps) {
    return <p className="whitespace-pre-wrap">{text.split(/(\[m:[0-9a-f-]{36}\])/g).map((part, index) => {
      const match = part.match(/^\[m:([0-9a-f-]{36})\]$/);
      return match ? <button key={index} className="text-primary underline" onClick={async () => {
        setError(""); setMemory(null);
        try { setMemory(await api.getAgentMemory(id, agent, match[1], round)); }
        catch (e) { setError(e instanceof Error ? e.message : "Could not load memory."); }
      }}>{part}</button> : <span key={index}>{part}</span>;
    })}</p>;
  }
  function Message() {
    return <MessagePrimitive.Root className="rounded border p-3">
      <MessagePrimitive.Parts components={{ Text: CitationText }} />
      <MessagePrimitive.Error><p role="alert"><ErrorPrimitive.Message /></p></MessagePrimitive.Error>
    </MessagePrimitive.Root>;
  }
  return <AssistantRuntimeProvider runtime={runtime}>
    <p className="text-sm">Knowledge through round {round}. Citations open the original memory below.</p>
    <ThreadPrimitive.Root className="space-y-4">
      <ThreadPrimitive.Viewport className="max-h-96 space-y-3 overflow-auto">
        <ThreadPrimitive.Messages components={{ UserMessage: Message, AssistantMessage: Message }} />
      </ThreadPrimitive.Viewport>
      <ComposerPrimitive.Root className="flex gap-3">
        <ComposerPrimitive.Input aria-label="Question" placeholder="What do you remember?" maxLength={2000} className="min-h-20 flex-1 rounded border p-3" />
        <ComposerPrimitive.Send className="rounded border px-4">Ask agent</ComposerPrimitive.Send>
      </ComposerPrimitive.Root>
    </ThreadPrimitive.Root>
    {error && <p role="alert">{error}</p>}
    {memory && <section aria-label="Cited memory" className="mt-4 rounded border p-4">
      <h2 className="font-semibold">Memory at round {memory.round}</h2>
      <p className="break-all text-xs">{memory.id} · {memory.agent_id}</p>
      <p className="mt-2 whitespace-pre-wrap">{memory.text}</p>
    </section>}
  </AssistantRuntimeProvider>;
}

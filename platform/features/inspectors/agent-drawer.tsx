"use client";

/**
 * One agent, opened from the run viewer: profile, memory state, its memories
 * (server-paged) and a retrieval preview with weight sliders.
 */
import { useRef } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError, api, type AgentInspection } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { MemoryTable } from "./memory-table";
import { RetrievalPreviewPanel } from "./retrieval-preview";

export const WIDE_SHEET = "w-full overflow-y-auto data-[side=right]:sm:max-w-2xl";
/**
 * The close button follows the content in the DOM, so a dialog's default first
 * focus lands on the drawer's first button and scrolls past its header. Focus
 * the title instead (a heading is also a good place for a screen reader to start).
 */
export const TITLE_FOCUS = "outline-none";

export function useAgentInspection(runId: string, agent: string | null) {
  return useQuery({
    queryKey: queryKeys.agent(runId, agent ?? ""),
    queryFn: () => api.inspectAgent(runId, agent ?? ""),
    enabled: agent !== null,
  });
}

export function AgentDrawer({
  runId,
  agent,
  onClose,
}: {
  runId: string;
  agent: string | null;
  onClose: () => void;
}) {
  const inspection = useAgentInspection(runId, agent);
  const title = useRef<HTMLHeadingElement>(null);
  return (
    <Sheet open={agent !== null} onOpenChange={(open) => (open ? null : onClose())}>
      <SheetContent className={WIDE_SHEET} initialFocus={title}>
        <SheetHeader>
          <SheetTitle ref={title} tabIndex={-1} className={TITLE_FOCUS}>
            {agent ?? "Agent"}
          </SheetTitle>
          <SheetDescription>
            {inspection.data
              ? `${inspection.data.profile.archetype.replaceAll("_", " ")} · ${inspection.data.memory_count} memories · through round ${inspection.data.final_round}`
              : "Loading agent…"}
          </SheetDescription>
        </SheetHeader>
        <div className="px-4 pb-6">
          {inspection.error ? (
            <p role="alert" className="text-destructive text-sm">
              {inspection.error instanceof ApiError
                ? inspection.error.message
                : String(inspection.error)}
            </p>
          ) : !inspection.data ? (
            <Skeleton className="h-64 w-full" />
          ) : (
            <AgentTabs runId={runId} inspection={inspection.data} />
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function AgentTabs({ runId, inspection }: { runId: string; inspection: AgentInspection }) {
  const agent = inspection.profile.agent_id;
  return (
    <Tabs defaultValue="profile">
      <TabsList>
        <TabsTrigger value="profile">Profile</TabsTrigger>
        <TabsTrigger value="state">Core &amp; beliefs</TabsTrigger>
        <TabsTrigger value="memories">Memories</TabsTrigger>
        <TabsTrigger value="retrieval">Retrieval</TabsTrigger>
      </TabsList>
      <TabsContent value="profile" className="pt-3">
        <Profile runId={runId} inspection={inspection} />
      </TabsContent>
      <TabsContent value="state" className="pt-3">
        <MemoryState inspection={inspection} />
      </TabsContent>
      <TabsContent value="memories" className="pt-3">
        <MemoryTable runId={runId} agent={agent} />
      </TabsContent>
      <TabsContent value="retrieval" className="pt-3">
        <RetrievalPreviewPanel runId={runId} inspection={inspection} />
      </TabsContent>
    </Tabs>
  );
}

function Pairs({ values }: { values: Record<string, number> }) {
  const entries = Object.entries(values);
  if (entries.length === 0) return <span className="text-muted-foreground">none</span>;
  return (
    <span className="flex flex-wrap gap-x-3 gap-y-1 font-mono text-xs">
      {entries.map(([name, value]) => (
        <span key={name}>
          {name.replaceAll("_", " ")} {Number(value).toLocaleString()}
        </span>
      ))}
    </span>
  );
}

function Profile({ runId, inspection }: { runId: string; inspection: AgentInspection }) {
  const { profile } = inspection;
  const rows: [string, React.ReactNode][] = [
    ["Name", profile.name],
    ["Archetype", profile.archetype.replaceAll("_", " ")],
    ["Goals", <ul key="goals" className="list-disc pl-4">{profile.goals.map((goal) => <li key={goal}>{goal}</li>)}</ul>],
    ["Traits", <Pairs key="traits" values={profile.traits ?? {}} />],
    ["Resources", <Pairs key="resources" values={profile.resources ?? {}} />],
    ["Trust", <Pairs key="trust" values={profile.trust ?? {}} />],
    [
      "Actions",
      <span key="actions" className="flex flex-wrap gap-1">
        {profile.action_set.map((action) => (
          <Badge key={action} variant="outline">{action}</Badge>
        ))}
      </span>,
    ],
    ["Retrieval weights", <Pairs key="weights" values={inspection.weights} />],
  ];
  return (
    <div className="space-y-3 text-sm">
      <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-2">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="min-w-0">{value}</dd>
          </div>
        ))}
      </dl>
      <Link
        className="text-sm underline"
        href={`/runs/${encodeURIComponent(runId)}/agents/${encodeURIComponent(profile.agent_id)}`}
      >
        Interview this agent →
      </Link>
    </div>
  );
}

function MemoryState({ inspection }: { inspection: AgentInspection }) {
  return (
    <div className="space-y-4 text-sm">
      <p className="text-muted-foreground text-xs">
        Core memory and beliefs keep their latest revision only, so this is the state at the end
        of what has run.
      </p>
      <section className="space-y-1">
        <h3 className="font-medium">
          Core memory{" "}
          <span className="text-muted-foreground text-xs font-normal">
            updated round {inspection.core.updated_round} · {inspection.core.block?.length ?? 0}/1000
            chars
          </span>
        </h3>
        <p className="bg-muted/40 rounded-md border p-3 whitespace-pre-wrap" data-testid="core-memory">
          {inspection.core.block || <span className="text-muted-foreground">Empty.</span>}
        </p>
      </section>
      <section className="space-y-1">
        <h3 className="font-medium">Beliefs ({inspection.beliefs.length})</h3>
        {inspection.beliefs.length === 0 ? (
          <p className="text-muted-foreground text-xs">No beliefs held yet.</p>
        ) : (
          <div className="rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Claim</TableHead>
                  <TableHead>Confidence</TableHead>
                  <TableHead>Round</TableHead>
                  <TableHead>Evidence</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {inspection.beliefs.map((belief) => (
                  <TableRow key={belief.id}>
                    <TableCell className="whitespace-normal">
                      {belief.subject} <span className="text-muted-foreground">{belief.predicate}</span>{" "}
                      {belief.object}
                    </TableCell>
                    <TableCell className="font-mono">{belief.confidence.toFixed(2)}</TableCell>
                    <TableCell>{belief.updated_round}</TableCell>
                    <TableCell>{belief.evidence_memory_ids?.length ?? 0}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
    </div>
  );
}

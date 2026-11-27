"use client";

/**
 * Three shadcn tables over a world's entities, relationships and rules, with
 * inline edit. No custom primitives (PRD 11.1): Table, Input and Badge, composed.
 *
 * The component is deliberately shared by a *draft* under review and an *approved*
 * world, because the edit payload is the same shape for both — the backend merges
 * a review round and a revision with the same code, and a second editor here would
 * be a second chance to disagree with it.
 *
 * Edits are collected as field patches keyed exactly as the backend keys them
 * (entity name, `source|type|target`, rule index) and only the fields the user
 * actually changed are sent. Posting whole rows would overwrite the evidence spans
 * and folded aliases this screen does not show.
 */
import { useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { Build, Edits, World } from "@/lib/api";

type Draft = Pick<World, "entities" | "relationships" | "rules" | "agent_profiles">;

type FieldPatch = Record<string, Record<string, string | number>>;

export type DraftEdits = {
  personas: NonNullable<Edits["personas"]>;
  entities: FieldPatch;
  relationships: FieldPatch;
  rules: FieldPatch;
  dropEntities: string[];
  dropRelationships: string[];
  dropRules: string[];
};

export const NO_EDITS: DraftEdits = {
  personas: {},
  entities: {},
  relationships: {},
  rules: {},
  dropEntities: [],
  dropRelationships: [],
  dropRules: [],
};

/** The key the backend addresses a relationship by. */
export const edgeKey = (edge: World["relationships"][number]) =>
  `${edge.source}|${edge.type}|${edge.target}`;

/** Only what changed, in the shape `PATCH /worlds/{id}` and the review both take. */
export function toEdits(edits: DraftEdits): Edits {
  return {
    personas: edits.personas,
    entities: edits.entities,
    relationships: edits.relationships,
    rules: edits.rules,
    drop_entities: edits.dropEntities,
    drop_relationships: edits.dropRelationships,
    drop_rules: edits.dropRules,
  } as Edits;
}

export function hasEdits(edits: DraftEdits): boolean {
  return (
    Object.keys(edits.personas).length > 0 ||
    Object.keys(edits.entities).length > 0 ||
    Object.keys(edits.relationships).length > 0 ||
    Object.keys(edits.rules).length > 0 ||
    edits.dropEntities.length > 0 ||
    edits.dropRelationships.length > 0 ||
    edits.dropRules.length > 0
  );
}

export function useDraftEdits() {
  const [edits, setEdits] = useState<DraftEdits>(NO_EDITS);

  const set = (
    table: "entities" | "relationships" | "rules",
    key: string,
    field: string,
    value: string | number,
  ) =>
    setEdits((current) => ({
      ...current,
      [table]: {
        ...current[table],
        [key]: { ...(current[table][key] ?? {}), [field]: value },
      },
    }));

  const drop = (table: "dropEntities" | "dropRelationships" | "dropRules", key: string) =>
    setEdits((current) => ({
      ...current,
      [table]: current[table].includes(key)
        ? current[table].filter((item) => item !== key)
        : [...current[table], key],
    }));

  const setPersona = (key: string, patch: NonNullable<Edits["personas"]>[string]) =>
    setEdits((current) => ({ ...current, personas: {
      ...current.personas, [key]: { ...current.personas[key], ...patch },
    } }));

  return { edits, set, setPersona, drop, reset: () => setEdits(NO_EDITS) };
}

type TablesProps = {
  world: Draft;
  editor?: ReturnType<typeof useDraftEdits>;
};

export function WorldTables({ world, editor }: TablesProps) {
  return (
    <div className="space-y-8">
      <EntityTable world={world} editor={editor} />
      <RelationshipTable world={world} editor={editor} />
      <RuleTable world={world} editor={editor} />
      <PersonaTable world={world} editor={editor} />
    </div>
  );
}

function Section({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h2 className="flex items-center gap-2 text-sm font-medium">
        {title}
        <Badge variant="secondary">{count}</Badge>
      </h2>
      <div className="overflow-x-auto rounded-md border">{children}</div>
    </section>
  );
}

/** A cell that is a plain value when read-only and an input when editable. */
function Cell({
  value,
  onChange,
  type = "text",
}: {
  value: string | number;
  onChange?: (value: string | number) => void;
  type?: "text" | "number";
}) {
  const [draft, setDraft] = useState<string>(String(value));
  if (!onChange) return <span className="text-sm">{value}</span>;
  return (
    <Input
      className="h-8"
      type={type}
      step={type === "number" ? "0.05" : undefined}
      value={draft}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        if (draft === String(value)) return;
        onChange(type === "number" ? Number(draft) : draft);
      }}
    />
  );
}

function Dropped({ on, onToggle }: { on: boolean; onToggle?: () => void }) {
  if (!onToggle) return null;
  return (
    <button
      type="button"
      onClick={onToggle}
      className="text-muted-foreground hover:text-foreground text-xs underline"
    >
      {on ? "keep" : "drop"}
    </button>
  );
}

function EntityTable({ world, editor }: TablesProps) {
  return (
    <Section title="Entities" count={world.entities.length}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Summary</TableHead>
            <TableHead className="w-24">Confidence</TableHead>
            <TableHead>Cited</TableHead>
            {editor ? <TableHead className="w-16" /> : null}
          </TableRow>
        </TableHeader>
        <TableBody>
          {world.entities.map((entity) => {
            const dropped = editor?.edits.dropEntities.includes(entity.name) ?? false;
            return (
              <TableRow key={entity.name} className={dropped ? "opacity-40 line-through" : ""}>
                <TableCell className="font-medium">
                  <Cell
                    value={entity.name}
                    onChange={
                      editor && !dropped
                        ? (value) => editor.set("entities", entity.name, "name", value)
                        : undefined
                    }
                  />
                  {entity.aliases.length > 0 ? (
                    <span className="text-muted-foreground block pt-1 text-xs">
                      also {entity.aliases.join(", ")}
                    </span>
                  ) : null}
                </TableCell>
                <TableCell>
                  <Badge variant="outline">{entity.type}</Badge>
                </TableCell>
                <TableCell className="max-w-md">
                  <Cell
                    value={entity.summary}
                    onChange={
                      editor && !dropped
                        ? (value) => editor.set("entities", entity.name, "summary", value)
                        : undefined
                    }
                  />
                </TableCell>
                <TableCell>
                  <Cell
                    value={entity.confidence}
                    type="number"
                    onChange={
                      editor && !dropped
                        ? (value) => editor.set("entities", entity.name, "confidence", value)
                        : undefined
                    }
                  />
                </TableCell>
                <TableCell className="text-muted-foreground text-xs">
                  {entity.provenance.length > 0
                    ? entity.provenance.map((span) => `${span.doc}#${span.chunk}`).join(", ")
                    : "—"}
                </TableCell>
                {editor ? (
                  <TableCell>
                    <Dropped
                      on={dropped}
                      onToggle={() => editor.drop("dropEntities", entity.name)}
                    />
                  </TableCell>
                ) : null}
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </Section>
  );
}

function RelationshipTable({ world, editor }: TablesProps) {
  return (
    <Section title="Relationships" count={world.relationships.length}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Source</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Target</TableHead>
            <TableHead className="w-24">Strength</TableHead>
            <TableHead>Cited</TableHead>
            {editor ? <TableHead className="w-16" /> : null}
          </TableRow>
        </TableHeader>
        <TableBody>
          {world.relationships.length === 0 ? (
            <TableRow>
              <TableCell colSpan={editor ? 6 : 5} className="text-muted-foreground text-sm">
                None extracted. Every agent would be in its own world.
              </TableCell>
            </TableRow>
          ) : (
            world.relationships.map((edge) => {
              const key = edgeKey(edge);
              const dropped = editor?.edits.dropRelationships.includes(key) ?? false;
              return (
                <TableRow key={key} className={dropped ? "opacity-40 line-through" : ""}>
                  <TableCell className="font-medium">{edge.source}</TableCell>
                  <TableCell>
                    <Badge variant="outline">{edge.type}</Badge>
                  </TableCell>
                  <TableCell className="font-medium">{edge.target}</TableCell>
                  <TableCell>
                    <Cell
                      value={edge.strength}
                      type="number"
                      onChange={
                        editor && !dropped
                          ? (value) => editor.set("relationships", key, "strength", value)
                          : undefined
                      }
                    />
                  </TableCell>
                  <TableCell className="text-muted-foreground text-xs">
                    {edge.provenance.map((span) => `${span.doc}#${span.chunk}`).join(", ") || "—"}
                  </TableCell>
                  {editor ? (
                    <TableCell>
                      <Dropped
                        on={dropped}
                        onToggle={() => editor.drop("dropRelationships", key)}
                      />
                    </TableCell>
                  ) : null}
                </TableRow>
              );
            })
          )}
        </TableBody>
      </Table>
    </Section>
  );
}

function RuleTable({ world, editor }: TablesProps) {
  return (
    <Section title="Rules" count={world.rules.length}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-28">Kind</TableHead>
            <TableHead>Statement</TableHead>
            <TableHead className="w-28">Enforced by</TableHead>
            <TableHead>Cited</TableHead>
            {editor ? <TableHead className="w-16" /> : null}
          </TableRow>
        </TableHeader>
        <TableBody>
          {world.rules.map((rule, index) => {
            // Rules have no natural name, so the backend addresses them by their
            // position in the list it handed out — which is this one.
            const key = String(index);
            const dropped = editor?.edits.dropRules.includes(key) ?? false;
            return (
              <TableRow key={key} className={dropped ? "opacity-40 line-through" : ""}>
                <TableCell>
                  <Badge variant="outline">{rule.kind}</Badge>
                </TableCell>
                <TableCell className="max-w-xl">
                  <Cell
                    value={rule.statement}
                    onChange={
                      editor && !dropped
                        ? (value) => editor.set("rules", key, "statement", value)
                        : undefined
                    }
                  />
                </TableCell>
                <TableCell>
                  <Badge variant={rule.enforced_by === "code" ? "default" : "secondary"}>
                    {rule.enforced_by}
                  </Badge>
                </TableCell>
                <TableCell className="text-muted-foreground text-xs">
                  {rule.provenance.map((span) => `${span.doc}#${span.chunk}`).join(", ") || "—"}
                </TableCell>
                {editor ? (
                  <TableCell>
                    <Dropped on={dropped} onToggle={() => editor.drop("dropRules", key)} />
                  </TableCell>
                ) : null}
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </Section>
  );
}

/** The graph report, as the warnings a reviewer should read before approving. */
export function GraphFindings({ graph }: { graph: Build["graph"] }) {
  const findings = useMemo(() => graph.findings ?? [], [graph.findings]);
  return (
    <section className="space-y-2">
      <h2 className="text-sm font-medium">Shape</h2>
      <div className="text-muted-foreground flex flex-wrap gap-3 text-xs">
        <span>{graph.entities} entities</span>
        <span>{graph.relationships} relationships</span>
        <span>density {graph.density}</span>
        <span>
          {graph.components} {graph.components === 1 ? "component" : "components"}
        </span>
      </div>
      {findings.length === 0 ? (
        <p className="text-muted-foreground text-sm">Nothing looks wrong with the shape.</p>
      ) : (
        <ul className="space-y-1">
          {findings.map((finding) => (
            <li key={finding.code} className="flex gap-2 text-sm">
              <Badge variant={finding.severity === "warning" ? "destructive" : "secondary"}>
                {finding.severity}
              </Badge>
              <span>
                {finding.message}
                {finding.entities.length > 0 ? (
                  <span className="text-muted-foreground"> ({finding.entities.join(", ")})</span>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Personas are synthetic starting assumptions; a reviewer can change every mechanism. */
function PersonaTable({ world, editor }: TablesProps) {
  return <section className="space-y-3">
    <h2 className="text-sm font-medium">Personas <Badge variant="secondary">{world.agent_profiles.length}</Badge></h2>
    <p className="text-muted-foreground text-sm">Synthetic profiles. Review their goals, traits and starting resources before approving.</p>
    {world.agent_profiles.map((original) => {
      const patch = editor?.edits.personas[original.agent_id];
      const persona = { ...original, ...patch };
      const change = (values: NonNullable<Edits["personas"]>[string]) => editor?.setPersona(original.agent_id, values);
      return <details key={original.agent_id} className="rounded-md border p-3">
        <summary className="cursor-pointer text-sm font-medium">{persona.name} · {original.archetype}</summary>
        <div className="mt-3 space-y-3 text-sm">
          <label className="block">Name
            <Input aria-label={`Name for ${original.agent_id}`} value={persona.name ?? original.name} disabled={!editor}
              onChange={(e) => change({ name: e.target.value })} />
          </label>
          <label className="block">Goals (one per line)
            <textarea aria-label={`Goals for ${original.agent_id}`} className="border-input mt-1 min-h-24 w-full rounded-md border p-2"
              value={(persona.goals ?? []).join("\n")} disabled={!editor}
              onChange={(e) => change({ goals: e.target.value.split("\n") })} />
          </label>
          <fieldset><legend>Traits (0 to 1)</legend><div className="grid gap-2 sm:grid-cols-3">
            {Object.entries(persona.traits ?? {}).map(([trait, value]) => <label key={trait}>{trait.replaceAll("_", " ")}
              <Input aria-label={`${trait} for ${original.agent_id}`} type="number" min="0" max="1" step="0.05" disabled={!editor} value={value}
                onChange={(e) => change({ traits: { ...persona.traits, [trait]: Number(e.target.value) } })} />
            </label>)}
          </div></fieldset>
          <fieldset><legend>Starting resources</legend><div className="grid gap-2 sm:grid-cols-3">
            {Object.entries(persona.resources ?? {}).map(([resource, value]) => <label key={resource}>{resource}
              <Input aria-label={`${resource} for ${original.agent_id}`} type="number" min="0" step={resource === "credibility" ? "0.05" : "1"} disabled={!editor} value={value}
                onChange={(e) => change({ resources: { ...persona.resources, [resource]: Number(e.target.value) } })} />
            </label>)}
          </div></fieldset>
          <label className="block">Initial beliefs (one per line)
            <textarea aria-label={`Beliefs for ${original.agent_id}`} className="border-input mt-1 min-h-16 w-full rounded-md border p-2"
              value={(persona.initial_beliefs ?? []).join("\n")} disabled={!editor}
              onChange={(e) => change({ initial_beliefs: e.target.value ? e.target.value.split("\n") : [] })} />
          </label>
          <fieldset><legend>Available actions</legend><div className="flex flex-wrap gap-3">
            {original.action_set.map((action) => <label key={action} className="flex items-center gap-1">
              <input type="checkbox" checked={persona.action_set?.includes(action) ?? false} disabled={!editor || action === "wait"}
                onChange={(e) => change({ action_set: e.target.checked ? [...(persona.action_set ?? []), action] : persona.action_set?.filter((a) => a !== action) })} />{action}
            </label>)}
          </div></fieldset>
          <details><summary className="cursor-pointer">Trust in other personas (0 to 1)</summary>
            <p className="text-muted-foreground my-2">0.5 is neutral. Explicit world-graph identity bindings supply directed follows strengths when generating.</p>
            <div className="grid gap-2 sm:grid-cols-3">{Object.entries(persona.trust ?? {}).map(([other, value]) => <label key={other}>{other}
              <Input aria-label={`Trust from ${original.agent_id} to ${other}`} type="number" min="0" max="1" step="0.05" disabled={!editor} value={value}
                onChange={(e) => change({ trust: { ...persona.trust, [other]: Number(e.target.value) } })} />
            </label>)}</div>
          </details>
        </div>
      </details>;
    })}
  </section>;
}

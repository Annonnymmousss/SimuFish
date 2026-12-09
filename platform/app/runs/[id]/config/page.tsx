"use client";

import Link from "next/link";
import { use, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";

export default function RunConfigPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <RunConfigView key={id} id={id} />;
}

function RunConfigView({ id }: { id: string }) {
  const [other, setOther] = useState("");
  const [paths, setPaths] = useState("");
  const [comparedTo, setComparedTo] = useState("");
  const config = useQuery({ queryKey: ["run-config", id], queryFn: () => api.getRunConfig(id) });
  const diff = useMutation({ mutationFn: () => api.diffRunConfig(id, other) });
  const validation = useMutation({
    mutationFn: () => api.compareRunConfig(id, other, paths.split("\n").map((p) => p.trim()).filter(Boolean)),
  });
  function resetResults() {
    diff.reset();
    validation.reset();
    setComparedTo("");
  }

  return (
    <div className="space-y-6">
      <Link href={`/runs/${encodeURIComponent(id)}`} className="text-muted-foreground text-sm hover:underline">
        ← Run viewer
      </Link>
      <h1 className="text-2xl font-semibold">Run configuration</h1>
      <p className="break-all text-sm">Run: {id}</p>
      {config.isPending ? <p>Loading configuration…</p> : null}
      {config.error ? <p role="alert">{config.error.message}</p> : null}
      {config.data ? (
        <section className="space-y-3">
          <h2 className="font-medium">Interview an agent</h2>
          <div className="flex flex-wrap gap-3">
            {Array.isArray(config.data.config.world.agent_profiles) && config.data.config.world.agent_profiles.map((profile) => {
              if (!profile || typeof profile !== "object" || Array.isArray(profile) || typeof profile.agent_id !== "string") return null;
              return <Link className="underline" key={profile.agent_id} href={`/runs/${encodeURIComponent(id)}/agents/${encodeURIComponent(profile.agent_id)}`}>{profile.agent_id}</Link>;
            })}
          </div>
          <p className="break-all font-mono text-sm">SHA-256: {config.data.config_hash}</p>
          <p className="text-muted-foreground text-sm">
            Saved when this run was created. Matching settings do not guarantee identical model responses.
          </p>
          <details>
            <summary className="cursor-pointer">View saved configuration</summary>
            <pre className="mt-3 max-h-96 overflow-auto rounded border p-3 text-xs">
              {JSON.stringify(config.data.config, null, 2)}
            </pre>
          </details>
        </section>
      ) : null}
      <section className="space-y-3 border-t pt-4">
        <h2 className="text-lg font-medium">Compare with another run</h2>
        <label className="block text-sm">
          Other run ID
          <input className="mt-1 block w-full rounded border p-2" value={other} disabled={diff.isPending || validation.isPending}
            onChange={(e) => { setOther(e.target.value); resetResults(); }} />
        </label>
        <Button disabled={!config.data || !other || diff.isPending || validation.isPending}
          onClick={() => { validation.reset(); setComparedTo(other); diff.mutate(); }}>Show differences</Button>
        {diff.error ? <p role="alert">{diff.error.message}</p> : null}
        {diff.data ? (
          <div className="space-y-2">
            <p className="break-all text-sm">Compared with {comparedTo}</p>
            {diff.data.differences.length ? (
              <ul className="space-y-2">
                {diff.data.differences.map((change) => (
                  <li className="overflow-auto rounded border p-2 text-xs" key={change.path}>
                    <p className="font-mono">{change.path}</p>
                    <pre>Before: {change.left_present ? JSON.stringify(change.left) : "(missing)"}</pre>
                    <pre>After: {change.right_present ? JSON.stringify(change.right) : "(missing)"}</pre>
                  </li>
                ))}
              </ul>
            ) : <p>No configuration differences.</p>}
          </div>
        ) : null}
        <label className="block text-sm">
          Declared intervention paths (one exact path per line; empty for A-vs-A)
          <textarea className="mt-1 block min-h-24 w-full rounded border p-2 font-mono" value={paths} disabled={diff.isPending || validation.isPending}
            onChange={(e) => { setPaths(e.target.value); validation.reset(); }} />
        </label>
        <Button disabled={!config.data || !other || validation.isPending || diff.isPending}
          onClick={() => validation.mutate()}>Validate comparison</Button>
        {validation.error ? <p role="alert">{validation.error.message}</p> : null}
        {validation.data ? <p role="status">Configuration differences match the declared intervention.
          Outcome analysis requires paired repeats and robustness checks.</p> : null}
      </section>
    </div>
  );
}

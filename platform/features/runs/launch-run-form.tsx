"use client";

/**
 * Launch runs from an approved world. Every field maps to `POST /runs`; the
 * defaults shown are the API's own, except that carrying memory must be chosen
 * explicitly and says, before launch, what it costs the comparison.
 */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError, api } from "@/lib/api";

export function LaunchRunForm({ worldId }: { worldId: string }) {
  const router = useRouter();
  const [seed, setSeed] = useState(7);
  const [rounds, setRounds] = useState(15);
  const [repeats, setRepeats] = useState(3);
  const [carryMemory, setCarryMemory] = useState(false);
  const launch = useMutation({
    mutationFn: () =>
      api.createRun({
        world_id: worldId,
        seed,
        rounds,
        repeats,
        carry_memory: carryMemory,
        convergence: true,
        declared_paths: [],
      }),
    onSuccess: (group) => {
      if (group.run_ids.length > 1) {
        toast.success(`${group.run_ids.length} paired runs launched; showing the first.`);
      }
      router.push(
        `/runs/${encodeURIComponent(group.run_id)}?group=${encodeURIComponent(group.repeat_group_id)}`,
      );
    },
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Launch a run</CardTitle>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            launch.mutate();
          }}
        >
          <div className="grid gap-3 sm:grid-cols-3">
            <NumberField label="Seed" value={seed} min={0} onChange={setSeed} />
            <NumberField label="Rounds" value={rounds} min={1} onChange={setRounds} />
            <NumberField label="Paired repeats" value={repeats} min={1} max={10} onChange={setRepeats} />
          </div>
          <p className="text-muted-foreground text-xs">
            Each repeat is a full run with its own paired seed, so model calls scale with
            rounds × repeats.
          </p>

          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-1"
              checked={carryMemory}
              onChange={(event) => setCarryMemory(event.target.checked)}
            />
            <span>
              Carry memory from earlier runs of this world
              <span className="text-muted-foreground block text-xs">
                Off by default. Agents start from what earlier runs learned.
              </span>
            </span>
          </label>
          {carryMemory ? (
            <p role="alert" className="border-destructive/60 bg-destructive/10 rounded-md border p-3 text-sm">
              Runs with inherited memory are <strong>not suitable for a clean A/B comparison</strong>:
              their agents do not start from the same knowledge as a fresh run.
            </p>
          ) : null}

          <div className="flex items-center gap-3">
            <Button type="submit" disabled={launch.isPending}>
              {launch.isPending ? "Launching…" : "Launch"}
            </Button>
            {launch.error ? (
              <span className="text-destructive text-sm">
                {launch.error instanceof ApiError
                  ? `${launch.error.code}: ${launch.error.message}`
                  : String(launch.error)}
              </span>
            ) : null}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function NumberField({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max?: number;
  onChange: (value: number) => void;
}) {
  return (
    <label className="space-y-1 text-sm">
      {label}
      <Input
        type="number"
        min={min}
        max={max}
        step={1}
        value={value}
        onChange={(event) => onChange(Math.trunc(Number(event.target.value)))}
      />
    </label>
  );
}

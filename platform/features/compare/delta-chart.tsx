"use client";

/**
 * Paired metric deltas (treatment − control, per seed) against the A-vs-A noise
 * band, as a shadcn chart over recharts. The band is the calibration group's
 * observed paired spread for the same metric and round: a delta inside it is no
 * larger than two identically configured runs already differ by.
 */
import { useMemo, useState } from "react";
import { Area, CartesianGrid, ComposedChart, Line, ReferenceLine, Scatter, XAxis, YAxis } from "recharts";
import { Button } from "@/components/ui/button";
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import type { RepeatResults } from "@/lib/api";

const config = {
  band: { label: "A-vs-A noise band", color: "var(--muted-foreground)" },
  delta: { label: "Mean paired delta", color: "var(--chart-1)" },
  outside: { label: "Outside the band", color: "var(--destructive)" },
} satisfies ChartConfig;

type Point = {
  round: number;
  delta: number;
  band?: [number, number];
  outside?: number;
};

export function series(
  deltas: RepeatResults["paired_deltas"],
  bands: RepeatResults["noise_bands"],
  metric: string,
): Point[] {
  return (deltas ?? []).flatMap((point) => {
    const summary = point.metrics[metric];
    if (!summary) return [];
    const delta = Number(summary.mean);
    const noise = (bands ?? []).find((b) => b.metric === metric && b.round_number === point.round_number);
    const band: [number, number] | undefined = noise ? [Number(noise.lower), Number(noise.upper)] : undefined;
    // Inclusive bands, as the divergence rule reads them.
    const outside = band && (delta < band[0] || delta > band[1]) ? delta : undefined;
    return [{ round: point.round_number, delta, band, outside }];
  });
}

export function DeltaChart({
  treatment,
  calibration,
  sustained,
}: {
  treatment: RepeatResults;
  calibration: RepeatResults;
  sustained: readonly string[];
}) {
  const { all, moved } = useMemo(() => {
    const names = new Set<string>();
    const nonzero = new Set<string>();
    for (const point of treatment.paired_deltas ?? []) {
      for (const [name, summary] of Object.entries(point.metrics)) {
        names.add(name);
        // Any seed's delta, not just the mean: opposite moves can cancel out.
        if (Number(summary.minimum) !== 0 || Number(summary.maximum) !== 0) nonzero.add(name);
      }
    }
    // Metrics the detector flagged first, then the rest alphabetically.
    const order = (a: string, b: string) =>
      Number(sustained.includes(b)) - Number(sustained.includes(a)) || a.localeCompare(b);
    return { all: [...names].sort(order), moved: [...names].filter((n) => nonzero.has(n) || sustained.includes(n)).sort(order) };
  }, [treatment.paired_deltas, sustained]);
  const [showAll, setShowAll] = useState(false);
  const metrics = showAll || moved.length === 0 ? all : moved;
  const [chosen, setChosen] = useState<string | null>(null);
  const metric = chosen && all.includes(chosen) ? chosen : metrics[0];
  const data = useMemo(
    () => (metric ? series(treatment.paired_deltas, calibration.noise_bands, metric) : []),
    [treatment.paired_deltas, calibration.noise_bands, metric],
  );
  if (!metric) {
    return <p className="text-muted-foreground rounded-md border p-6 text-sm">No paired deltas yet.</p>;
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Metric">
        {metrics.map((name) => (
          <Button
            key={name}
            size="xs"
            variant={name === metric ? "default" : "outline"}
            aria-pressed={name === metric}
            onClick={() => setChosen(name)}
          >
            {name}
            {sustained.includes(name) ? " ●" : ""}
          </Button>
        ))}
        {moved.length && moved.length < all.length ? (
          <Button size="xs" variant="ghost" onClick={() => setShowAll(!showAll)}>
            {showAll ? `Only the ${moved.length} that moved` : `Show all ${all.length} metrics`}
          </Button>
        ) : null}
      </div>
      <ChartContainer config={config} className="h-72 w-full" data-testid="delta-chart">
        <ComposedChart data={data} margin={{ left: 0, right: 12, top: 8 }}>
          <CartesianGrid vertical={false} />
          <XAxis dataKey="round" tickLine={false} axisLine={false} label={{ value: "round", position: "insideBottomRight", offset: -4 }} />
          <YAxis tickLine={false} axisLine={false} width={48} />
          <ReferenceLine y={0} stroke="var(--border)" />
          <Area
            dataKey="band"
            type="stepAfter"
            stroke="none"
            fill="var(--color-band)"
            fillOpacity={0.18}
            isAnimationActive={false}
          />
          <Line dataKey="delta" stroke="var(--color-delta)" strokeWidth={2} dot={{ r: 3 }} isAnimationActive={false} />
          <Scatter dataKey="outside" fill="var(--color-outside)" isAnimationActive={false} />
          <ChartTooltip content={<ChartTooltipContent labelFormatter={(_, p) => `Round ${p?.[0]?.payload?.round ?? ""}`} />} />
          <ChartLegend content={<ChartLegendContent />} />
        </ComposedChart>
      </ChartContainer>
      <p className="text-muted-foreground text-xs">
        Delta = treatment − control for each seed, averaged over seeds. The band is the A-vs-A calibration&apos;s
        largest paired difference at that round; ● marks metrics the detector found outside it for two consecutive
        rounds.
      </p>
    </div>
  );
}

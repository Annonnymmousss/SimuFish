"use client";

/**
 * Per-round metrics and the round timeline, as shadcn charts over recharts (PRD
 * 11.1: no custom charts). Both read only rounds whose metrics have arrived; an
 * unresolved round is absent rather than plotted as zero.
 */
import { useMemo } from "react";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  LineChart,
  Scatter,
  XAxis,
  YAxis,
} from "recharts";
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import type { StreamRecord } from "@/lib/api";
import { rounds } from "./stream-model";

// The stock theme's chart colours are greys, so series also differ by meaning
// (rejections use the theme's own destructive token) and by dash, not by palette.
const metricsConfig = {
  accepted: { label: "Accepted actions", color: "var(--chart-1)" },
  rejected: { label: "Rejected actions", color: "var(--destructive)" },
  failed: { label: "Failed turns", color: "var(--chart-3)" },
} satisfies ChartConfig;

const DASH: Partial<Record<keyof typeof metricsConfig, string>> = { failed: "5 4" };

const timelineConfig = {
  events: { label: "Events", color: "var(--chart-1)" },
  beliefs: { label: "Belief changes", color: "var(--chart-4)" },
  rejections: { label: "Rejected attempts", color: "var(--destructive)" },
} satisfies ChartConfig;

function Empty() {
  return (
    <p className="text-muted-foreground rounded-md border p-6 text-sm">
      Charts start when the first round resolves.
    </p>
  );
}

export function RunMetricsChart({ records }: { records: readonly StreamRecord[] }) {
  const data = useMemo(() => rounds(records), [records]);
  if (data.length === 0) return <Empty />;
  return (
    <ChartContainer config={metricsConfig} className="h-72 w-full" data-testid="metrics-chart">
      <LineChart data={data} margin={{ left: 0, right: 12, top: 8 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="round" tickLine={false} axisLine={false} />
        <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={32} />
        <ChartTooltip content={<ChartTooltipContent labelFormatter={(v) => `Round ${v}`} />} />
        <ChartLegend content={<ChartLegendContent />} />
        {(Object.keys(metricsConfig) as (keyof typeof metricsConfig)[]).map((key) => (
          <Line
            key={key}
            dataKey={key}
            type="monotone"
            stroke={`var(--color-${key})`}
            strokeWidth={2}
            strokeDasharray={DASH[key]}
            dot={data.length < 30}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ChartContainer>
  );
}

/**
 * Events per round as bars, with markers for the rounds where a belief changed or
 * an action was rejected: where to look in the feed for why the run turned.
 */
export function RunTimelineChart({ records }: { records: readonly StreamRecord[] }) {
  const data = useMemo(() => rounds(records), [records]);
  if (data.length === 0) return <Empty />;
  // A marker sits on the round only when it has something to mark.
  const marked = data.map((point) => ({
    ...point,
    beliefs: point.beliefs > 0 ? point.beliefs : null,
    rejections: point.rejections > 0 ? point.rejections : null,
  }));
  return (
    <ChartContainer config={timelineConfig} className="h-72 w-full" data-testid="timeline-chart">
      <ComposedChart data={marked} margin={{ left: 0, right: 12, top: 8 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="round" tickLine={false} axisLine={false} />
        <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={32} />
        <ChartTooltip content={<ChartTooltipContent labelFormatter={(v) => `Round ${v}`} />} />
        <ChartLegend content={<ChartLegendContent />} />
        <Bar dataKey="events" fill="var(--color-events)" radius={3} isAnimationActive={false} />
        <Scatter
          dataKey="beliefs"
          fill="var(--color-beliefs)"
          shape="diamond"
          isAnimationActive={false}
        />
        <Scatter
          dataKey="rejections"
          fill="var(--color-rejections)"
          shape="cross"
          isAnimationActive={false}
        />
      </ComposedChart>
    </ChartContainer>
  );
}

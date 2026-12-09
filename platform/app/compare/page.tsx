"use client";

import { use } from "react";
import { CompareView } from "@/features/compare/compare-view";

export default function ComparePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = use(searchParams);
  const one = (value: string | string[] | undefined) => (typeof value === "string" ? value : undefined);
  const control = one(params.control);
  const treatment = one(params.treatment);
  const calibration = one(params.calibration);
  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Compare conditions</h1>
        <p className="text-muted-foreground text-sm">
          A treatment is judged against a same-configuration calibration, not against zero: only differences larger than
          two identical runs already show count.
        </p>
      </div>
      <CompareView key={`${control}:${treatment}:${calibration}`} control={control} treatment={treatment} calibration={calibration} />
    </div>
  );
}

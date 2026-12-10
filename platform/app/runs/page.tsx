"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/features/shell/page-header";

export default function RunsPage() {
  const [id, setId] = useState("");
  const router = useRouter();
  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="Runs"
        title="Open a run"
        description="Runs are launched from an approved world. Paste a run ID to open its live viewer."
      />
      <form
        className="flex max-w-xl gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          router.push(`/runs/${encodeURIComponent(id.trim())}`);
        }}
      >
        <Input
          required
          aria-label="Run ID"
          placeholder="Run ID"
          className="font-mono"
          value={id}
          onChange={(e) => setId(e.target.value)}
        />
        <Button type="submit" disabled={!id.trim()}>
          Open run
        </Button>
      </form>
    </div>
  );
}

"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";

export default function RunsPage() {
  const [id, setId] = useState("");
  const router = useRouter();
  return (
    <form className="max-w-xl space-y-4" onSubmit={(e) => {
      e.preventDefault();
      router.push(`/runs/${encodeURIComponent(id.trim())}`);
    }}>
      <h1 className="text-2xl font-semibold">Run provenance</h1>
      <label className="block text-sm">Run ID
        <input required value={id} onChange={(e) => setId(e.target.value)}
          className="mt-1 block w-full rounded border p-2" />
      </label>
      <Button type="submit" disabled={!id.trim()}>Inspect configuration</Button>
    </form>
  );
}

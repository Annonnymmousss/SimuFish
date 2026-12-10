"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { useCreateScenario } from "./use-scenarios";

const MAX_SEED_DOCS = 5;

export function ScenarioCreateForm() {
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [seedDocs, setSeedDocs] = useState("");
  const create = useCreateScenario();

  function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    const docs = seedDocs
      .split("\n---\n")
      .map((doc) => doc.trim())
      .filter(Boolean)
      .slice(0, MAX_SEED_DOCS);

    create.mutate(
      { title, prompt, seed_docs: docs },
      {
        onSuccess: (scenario) => {
          toast.success(`Created "${scenario.title}"`);
          setTitle("");
          setPrompt("");
          setSeedDocs("");
        },
        onError: (error) => {
          const message =
            error instanceof ApiError ? `${error.code}: ${error.message}` : String(error);
          toast.error(message);
        },
      },
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-baseline gap-3 text-base">
          <span className="text-muted-foreground font-mono text-xs">01</span>New scenario
        </CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="space-y-4">
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Title — e.g. AI HR-tech entrant, India"
            maxLength={200}
            required
          />
          <Textarea
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Describe the situation in plain language (at least 20 characters)."
            rows={4}
            required
          />
          <Textarea
            value={seedDocs}
            onChange={(e) => setSeedDocs(e.target.value)}
            placeholder={`Optional seed documents, separated by a line containing ---\nUp to ${MAX_SEED_DOCS}.`}
            rows={3}
          />
          <div className="flex items-center gap-3">
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? "Creating…" : "Create scenario"}
            </Button>
            <span className="text-muted-foreground text-xs">
              Validated twice: HTTP shape, then domain invariants.
            </span>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

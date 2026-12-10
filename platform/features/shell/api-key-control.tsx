"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { KeyRoundIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { readApiKey, subscribeApiKey, writeApiKey } from "@/lib/api-key";

/**
 * Where a person unlocks writes on a deployment that requires `X-API-Key`.
 * Reading works without it; building, running and reporting do not.
 */
export function ApiKeyControl() {
  const stored = useSyncExternalStore(subscribeApiKey, readApiKey, () => null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const label = stored ? "Write key set" : "Set write key";

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !root.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  return (
    <div ref={root} className="relative">
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        aria-expanded={open}
        title={label}
        onClick={() => setOpen((v) => !v)}
        className="relative"
      >
        <KeyRoundIcon />
        {stored ? (
          <span aria-hidden className="bg-foreground absolute top-1 right-1 size-1.5 rounded-full" />
        ) : null}
      </Button>
      {open ? (
        <form
          className="bg-popover absolute top-10 right-0 z-50 w-72 space-y-3 rounded-lg border p-4"
          onSubmit={(event) => {
            event.preventDefault();
            writeApiKey(draft);
            setDraft("");
            setOpen(false);
          }}
        >
          <p className="eyebrow">{label}</p>
          <Input
            type="password"
            autoComplete="off"
            placeholder="X-API-Key"
            aria-label="API key for writes"
            value={draft}
            autoFocus
            onChange={(event) => setDraft(event.target.value)}
          />
          <p className="text-muted-foreground text-xs">
            Kept in this browser only. Needed to build, run and report.
          </p>
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={!draft.trim()}>
              Save
            </Button>
            {stored ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  writeApiKey(null);
                  setOpen(false);
                }}
              >
                Clear
              </Button>
            ) : null}
          </div>
        </form>
      ) : null}
    </div>
  );
}

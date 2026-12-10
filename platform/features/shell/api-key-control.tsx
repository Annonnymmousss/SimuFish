"use client";

import { useState, useSyncExternalStore } from "react";
import { KeyRoundIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SidebarMenu, SidebarMenuButton, SidebarMenuItem } from "@/components/ui/sidebar";
import { readApiKey, subscribeApiKey, writeApiKey } from "@/lib/api-key";

/**
 * Where a person unlocks writes on a deployment that requires `X-API-Key`.
 * Reading works without it; building, running and reporting do not.
 */
export function ApiKeyControl() {
  const stored = useSyncExternalStore(subscribeApiKey, readApiKey, () => null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const label = stored ? "Write key set" : "Set write key";

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <SidebarMenuButton tooltip={label} onClick={() => setOpen((v) => !v)}>
          <KeyRoundIcon />
          <span>{label}</span>
        </SidebarMenuButton>
      </SidebarMenuItem>
      {open && (
        <SidebarMenuItem>
          <form
            className="flex flex-col gap-2 px-2 pb-2"
            onSubmit={(event) => {
              event.preventDefault();
              writeApiKey(draft);
              setDraft("");
              setOpen(false);
            }}
          >
            <Input
              type="password"
              autoComplete="off"
              placeholder="X-API-Key"
              aria-label="API key for writes"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
            />
            <p className="text-xs text-muted-foreground">
              Kept in this browser only. Needed to build, run and report.
            </p>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={!draft.trim()}>
                Save
              </Button>
              {stored && (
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
              )}
            </div>
          </form>
        </SidebarMenuItem>
      )}
    </SidebarMenu>
  );
}

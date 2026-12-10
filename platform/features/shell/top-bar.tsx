"use client";

/**
 * The application shell: a single quiet bar. Wordmark on the left, the three
 * places on a segmented control in the middle, and the deployment's state on
 * the right (backend readiness, the write key, light or dark).
 */
import { Suspense } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "cn";
import { SystemStatus } from "@/features/system/system-status";
import { ApiKeyControl } from "./api-key-control";
import { ThemeToggle } from "./theme-toggle";

const NAV = [
  // A world and a build are reached from their scenario, so the scenario list
  // owns every world-builder route.
  { title: "Scenarios", href: "/", owns: ["/", "/scenarios", "/builds", "/worlds"] },
  { title: "Runs", href: "/runs", owns: ["/runs"] },
  { title: "Compare", href: "/compare", owns: ["/compare"] },
] as const;

function isActive(pathname: string, owns: readonly string[]): boolean {
  return owns.some((prefix) =>
    prefix === "/" ? pathname === "/" : pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function ActiveNav() {
  return <Nav pathname={usePathname()} />;
}

function Nav({ pathname }: { pathname: string | null }) {
  return (
    <nav aria-label="Main navigation" className="bg-muted/60 flex items-center rounded-md border p-0.5">
      {NAV.map((item) => {
        const active = pathname !== null && isActive(pathname, item.owns);
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "rounded-[calc(var(--radius)-2px)] px-3 py-1 font-mono text-[11px] tracking-[0.12em] uppercase transition-colors",
              active
                ? "bg-background text-foreground ring-border ring-1"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {item.title}
          </Link>
        );
      })}
    </nav>
  );
}

export function TopBar() {
  return (
    <header className="bg-background/95 sticky top-0 z-40 border-b">
      <div className="mx-auto flex h-14 w-full max-w-7xl items-center gap-4 px-6">
        <Link href="/" className="flex items-center gap-2.5" aria-label="SimuFish home">
          <span aria-hidden className="bg-foreground size-2.5 rounded-[2px]" />
          <span className="font-mono text-[13px] font-semibold tracking-[0.28em]">SIMUFISH</span>
        </Link>
        <div className="flex flex-1 justify-center">
          {/* The pathname is request data: Next prerenders the links without it. */}
          <Suspense fallback={<Nav pathname={null} />}>
            <ActiveNav />
          </Suspense>
        </div>
        <div className="flex items-center gap-1">
          <SystemStatus />
          <ApiKeyControl />
          <ThemeToggle />
        </div>
      </div>
    </header>
  );
}

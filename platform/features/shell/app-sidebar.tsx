"use client";

/**
 * The application shell's navigation, assembled from shadcn's `sidebar` block
 * (Phase 13: assembly, not design). Only the parts the demo path uses are kept:
 * a header, one navigation group and a footer with the theme toggle.
 */
import { Suspense } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { FlaskConicalIcon, GitCompareIcon, LayersIcon, PlayIcon } from "lucide-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
} from "@/components/ui/sidebar";
import { ApiKeyControl } from "./api-key-control";
import { ThemeToggle } from "./theme-toggle";

const NAV = [
  // A world and a build are reached from their scenario, so the scenario list
  // owns every world-builder route.
  { title: "Scenarios", href: "/", icon: LayersIcon, owns: ["/", "/scenarios", "/builds", "/worlds"] },
  { title: "Runs", href: "/runs", icon: PlayIcon, owns: ["/runs"] },
  { title: "Compare", href: "/compare", icon: GitCompareIcon, owns: ["/compare"] },
] as const;

function isActive(pathname: string, owns: readonly string[]): boolean {
  return owns.some((prefix) =>
    prefix === "/" ? pathname === "/" : pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function ActiveNavItems() {
  return <NavItems pathname={usePathname()} />;
}

function NavItems({ pathname }: { pathname: string | null }) {
  return (
    <SidebarMenu aria-label="Main navigation">
      {NAV.map((item) => (
        <SidebarMenuItem key={item.href}>
          <SidebarMenuButton
            isActive={pathname !== null && isActive(pathname, item.owns)}
            tooltip={item.title}
            render={<Link href={item.href} />}
          >
            <item.icon />
            <span>{item.title}</span>
          </SidebarMenuButton>
        </SidebarMenuItem>
      ))}
    </SidebarMenu>
  );
}

export function AppSidebar() {
  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" render={<Link href="/" />} tooltip="SimuFish">
              <FlaskConicalIcon />
              <span className="font-semibold tracking-tight">SimuFish</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Simulator</SidebarGroupLabel>
          <SidebarGroupContent>
            {/* The pathname is request data: Next prerenders the links without it. */}
            <Suspense fallback={<NavItems pathname={null} />}>
              <ActiveNavItems />
            </Suspense>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter>
        <ApiKeyControl />
        <ThemeToggle />
      </SidebarFooter>
      <SidebarRail />
    </Sidebar>
  );
}

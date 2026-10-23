import { Skeleton } from "@/components/ui/skeleton";

/**
 * Wraps the page in a Suspense boundary, which is what lets a route that reads
 * `params` prerender a static shell in this Next version. It is also the loading
 * state the frontend practices ask for on every async surface.
 */
export default function Loading() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-8 w-72" />
      <Skeleton className="h-48 w-full" />
      <Skeleton className="h-48 w-full" />
    </div>
  );
}

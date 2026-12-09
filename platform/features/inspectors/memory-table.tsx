"use client";

/**
 * An agent's memories, paged on the server: shadcn's data-table pattern over
 * TanStack Table with manual pagination, so only one page is ever fetched.
 */
import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type PaginationState,
} from "@tanstack/react-table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, type MemoryKind, type MemoryPage } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

type Memory = MemoryPage["items"][number];

const KINDS: readonly MemoryKind[] = ["observation", "reflection", "belief", "semantic", "summary"];

const columns: ColumnDef<Memory>[] = [
  { accessorKey: "round", header: "Round" },
  {
    accessorKey: "kind",
    header: "Kind",
    cell: ({ row }) => <Badge variant="outline">{row.original.kind}</Badge>,
  },
  { accessorKey: "importance", header: "Imp." },
  {
    accessorKey: "text",
    header: "Memory",
    cell: ({ row }) => (
      <span className="line-clamp-3 whitespace-normal" title={row.original.text}>
        {row.original.text}
      </span>
    ),
  },
  {
    id: "validity",
    header: "Valid",
    cell: ({ row }) => {
      const { valid_from, valid_to, superseded_by } = row.original;
      return (
        <span className="text-xs whitespace-nowrap">
          {valid_from}–{valid_to ?? "now"}
          {superseded_by ? <Badge variant="secondary" className="ml-1">superseded</Badge> : null}
        </span>
      );
    },
  },
  {
    id: "use",
    header: "Used",
    cell: ({ row }) => (
      <span className="text-xs whitespace-nowrap">
        {row.original.access_count}× · decay {row.original.decay.toFixed(2)}
      </span>
    ),
  },
];

export function MemoryTable({ runId, agent }: { runId: string; agent: string }) {
  const [pagination, setPagination] = useState<PaginationState>({ pageIndex: 0, pageSize: 10 });
  const [kind, setKind] = useState<MemoryKind | undefined>(undefined);
  const page = { offset: pagination.pageIndex * pagination.pageSize, limit: pagination.pageSize, kind };
  const query = useQuery({
    queryKey: queryKeys.agentMemories(runId, agent, page),
    queryFn: () => api.listAgentMemories(runId, agent, page),
    placeholderData: keepPreviousData,
  });
  const total = query.data?.total ?? 0;
  // shadcn's data-table pattern. The React Compiler is not enabled here; if it
  // ever is, it skips this component rather than memoizing TanStack's functions.
  // eslint-disable-next-line react-hooks/incompatible-library
  const table = useReactTable({
    data: (query.data?.items ?? []) as Memory[],
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    rowCount: total,
    state: { pagination },
    onPaginationChange: setPagination,
    getRowId: (row) => row.id,
  });
  const first = total === 0 ? 0 : page.offset + 1;
  const last = Math.min(page.offset + pagination.pageSize, total);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Memory kind">
        {[undefined, ...KINDS].map((value) => (
          <Button
            key={value ?? "all"}
            size="xs"
            variant={kind === value ? "default" : "outline"}
            onClick={() => {
              setKind(value);
              setPagination((current) => ({ ...current, pageIndex: 0 }));
            }}
          >
            {value ?? "all"}
          </Button>
        ))}
      </div>
      <div className="rounded-md border">
        <Table>
          <TableHeader>
            {table.getHeaderGroups().map((group) => (
              <TableRow key={group.id}>
                {group.headers.map((header) => (
                  <TableHead key={header.id}>
                    {flexRender(header.column.columnDef.header, header.getContext())}
                  </TableHead>
                ))}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {table.getRowModel().rows.length ? (
              table.getRowModel().rows.map((row) => (
                <TableRow key={row.id}>
                  {row.getVisibleCells().map((cell) => (
                    <TableCell key={cell.id} className="align-top">
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </TableCell>
                  ))}
                </TableRow>
              ))
            ) : (
              <TableRow>
                <TableCell colSpan={columns.length} className="text-muted-foreground h-16 text-center">
                  {query.isPending ? "Loading…" : "No memories."}
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      <div className="flex items-center justify-between text-xs">
        <span className="text-muted-foreground" data-testid="memory-range">
          {first}–{last} of {total}
        </span>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={!table.getCanPreviousPage()}
            onClick={() => table.previousPage()}
          >
            Previous
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={!table.getCanNextPage()}
            onClick={() => table.nextPage()}
          >
            Next
          </Button>
        </div>
      </div>
    </div>
  );
}

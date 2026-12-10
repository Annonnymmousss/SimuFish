import type { ReactNode } from "react";
import Link from "next/link";

/**
 * Every page opens the same way: a monospaced eyebrow, one heading, a line of
 * plain description, and optional actions on the right.
 */
export function PageHeader({
  eyebrow,
  title,
  description,
  back,
  actions,
  children,
}: {
  eyebrow: string;
  title: ReactNode;
  description?: ReactNode;
  back?: { href: string; label: string };
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="flex flex-wrap items-end justify-between gap-6 border-b pb-8">
      <div className="max-w-3xl space-y-3">
        <p className="eyebrow flex items-center gap-2">
          {back ? (
            <>
              <Link href={back.href} className="hover:text-foreground">
                ← {back.label}
              </Link>
              <span aria-hidden>/</span>
            </>
          ) : null}
          {eyebrow}
        </p>
        <h1 className="text-3xl font-semibold tracking-tight text-balance">{title}</h1>
        {description ? <div className="text-muted-foreground text-sm leading-relaxed">{description}</div> : null}
        {children}
      </div>
      {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
    </section>
  );
}

/** A numbered section label: "02  New scenario". */
export function SectionLabel({ index, children }: { index: number; children: ReactNode }) {
  return (
    <h2 className="flex items-baseline gap-3">
      <span className="text-muted-foreground font-mono text-xs">{String(index).padStart(2, "0")}</span>
      <span className="text-sm font-semibold tracking-tight">{children}</span>
    </h2>
  );
}

"use client";

import Link from "next/link";
import { Users } from "lucide-react";

import { SEARCH_KIND_LABELS, useSimilar } from "@/lib/search";

/**
 * A quiet hint under a name field: existing people or organizations with a similar name
 * (spelling variants, titles, other scripts). Nothing is blocked; the user decides.
 */
export function SimilarRecords({
  kind,
  name,
  excludeId,
}: {
  kind: "person" | "organization";
  name: string;
  excludeId?: string;
}) {
  const { data } = useSimilar(kind, name, excludeId);
  if (!data?.length) return null;
  return (
    <div role="status" className="rounded-lg border border-dashed bg-muted/40 px-3 py-2 text-sm">
      <p className="mb-1 flex items-center gap-1.5 font-medium">
        <Users className="size-4 text-muted-foreground" aria-hidden />
        {kind === "person" ? "پرونده با نام مشابه" : "سازمان با نام مشابه"}
      </p>
      <ul className="space-y-0.5 text-muted-foreground">
        {data.map((r) => (
          <li key={`${r.kind}-${r.id}`}>
            {r.link ? (
              <Link href={r.link} target="_blank" className="font-medium text-foreground underline underline-offset-4">
                {r.full_name}
              </Link>
            ) : (
              <span className="font-medium text-foreground">{r.full_name}</span>
            )}{" "}
            ({SEARCH_KIND_LABELS[r.kind]}
            {r.subtitle ? `، ${r.subtitle}` : ""}
            {r.owner ? `، مسئول: ${r.owner.full_name}` : ""})
          </li>
        ))}
      </ul>
    </div>
  );
}

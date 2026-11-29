import { useQuery } from "@tanstack/react-query";

import { apiFetch } from "@/lib/api";
import type { UserRef } from "@/lib/types";
import { useDebounced } from "@/lib/use-debounced";

export type SearchKind = "customer" | "lead" | "organization" | "deal" | "ticket" | "note";

export type SearchResult = {
  kind: SearchKind;
  id: string;
  title: string;
  subtitle: string | null;
  snippet: string | null;
  link: string;
  match: "contact" | "name" | "text" | "meaning";
  score: number;
};

export type SearchResponse = { q: string; semantic: boolean; results: SearchResult[] };

export type SimilarRecord = {
  kind: SearchKind;
  id: string;
  full_name: string;
  subtitle: string | null;
  owner: UserRef | null;
  access: "full" | "limited";
  link: string | null;
  score: number;
};

export const SEARCH_KIND_LABELS: Record<SearchKind, string> = {
  customer: "مشتری",
  lead: "مشتری احتمالی",
  organization: "سازمان",
  deal: "فروش",
  ticket: "تیکت",
  note: "یادداشت",
};

/** Records with a similar name while a person or organization is being typed. */
export function useSimilar(kind: "person" | "organization", name: string, excludeId?: string) {
  const debounced = useDebounced(name.trim(), 400);
  return useQuery({
    queryKey: ["search", "similar", kind, debounced, excludeId ?? null],
    queryFn: () =>
      apiFetch<SimilarRecord[]>(
        `/search/similar?${new URLSearchParams({ kind, name: debounced, ...(excludeId ? { exclude_id: excludeId } : {}) })}`,
      ),
    enabled: debounced.replace(/\s/g, "").length >= 3,
    staleTime: 30_000,
  });
}

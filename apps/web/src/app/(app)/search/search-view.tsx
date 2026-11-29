"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";

import { PageHeader } from "@/components/layout/page-header";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, apiFetch } from "@/lib/api";
import { SEARCH_KIND_LABELS, type SearchResponse, type SearchResult } from "@/lib/search";

const MATCH_LABELS: Record<SearchResult["match"], string> = {
  contact: "موبایل یا ایمیل",
  name: "نام",
  text: "متن",
  meaning: "هم‌معنا",
};

export function SearchView() {
  const params = useSearchParams();
  const router = useRouter();
  const q = (params.get("q") ?? "").trim();
  const { data, error, isFetching } = useQuery({
    queryKey: ["search", q],
    queryFn: () => apiFetch<SearchResponse>(`/search?${new URLSearchParams({ q })}`),
    enabled: q.length >= 2,
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="جست‌وجو"
        description="در نام‌ها، یادداشت‌ها، فروش‌ها و تیکت‌هایی که به آنها دسترسی کامل دارید."
      />
      <form
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          const value = new FormData(e.currentTarget).get("q")?.toString().trim() ?? "";
          router.replace(`/search?${new URLSearchParams({ q: value })}`);
        }}
      >
        <label htmlFor="search-page-q" className="sr-only">
          عبارت جست‌وجو
        </label>
        <input
          key={q}
          id="search-page-q"
          name="q"
          type="search"
          defaultValue={q}
          placeholder="نام، شماره موبایل، یا موضوع؛ مثلاً «مشتریانی که از قیمت گله داشتند»"
          className="h-11 w-full rounded-lg border bg-card px-3 text-base outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
        />
      </form>

      {q.length < 2 ? (
        <p className="text-muted-foreground">حداقل دو حرف بنویسید.</p>
      ) : error ? (
        <p className="text-destructive" role="alert">
          {error instanceof ApiError ? error.message : "جست‌وجو انجام نشد."}
        </p>
      ) : !data || (isFetching && data.q !== q) ? (
        <div className="space-y-3" aria-busy>
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-20 w-full" />
          ))}
        </div>
      ) : data.results.length === 0 ? (
        <p className="text-muted-foreground" role="status">
          چیزی پیدا نشد.
        </p>
      ) : (
        <>
          <p className="text-sm text-muted-foreground" role="status">
            {data.results.length.toLocaleString("fa-IR")} نتیجه
            {data.results.some((r) => r.match === "meaning") ? " · شامل نتایج هم‌معنا" : ""}
          </p>
          <ul className="space-y-3">
            {data.results.map((r) => (
              <li key={`${r.kind}-${r.id}`}>
                <Card className="transition-colors hover:bg-muted/40">
                  <CardContent className="space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="secondary">{SEARCH_KIND_LABELS[r.kind]}</Badge>
                      <Link href={r.link} className="text-lg font-semibold hover:underline">
                        {r.title}
                      </Link>
                      {r.subtitle ? <span className="text-muted-foreground">· {r.subtitle}</span> : null}
                      <span className="ms-auto flex items-center gap-1 text-sm text-muted-foreground">
                        {r.match === "meaning" ? <Sparkles className="size-3.5" aria-hidden /> : null}
                        {MATCH_LABELS[r.match]}
                      </span>
                    </div>
                    {r.snippet ? <p className="leading-7 text-muted-foreground">{r.snippet}</p> : null}
                  </CardContent>
                </Card>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

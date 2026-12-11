import { keepPreviousData, useQuery } from "@tanstack/react-query";

import {
  getJson,
  type Evaluation,
  type Overview,
  type QuoteDetail,
  type QuotePage,
  type ReportKind,
  type ReportList,
  type ReportOut,
  type RunDetail,
  type RunPage,
} from "./client";

export interface QuoteFilters {
  q: string;
  speaker: string;
  state: string;
  since: string;
  until: string;
  page: number;
}

export const FILTER_KEYS = ["q", "speaker", "state", "since", "until"] as const;

/** The query string for a search: empty values and page 1 are left out. */
export function filterQuery(filters: Partial<QuoteFilters>): string {
  const params = new URLSearchParams();
  for (const key of FILTER_KEYS) {
    const value = filters[key]?.trim();
    if (value) params.set(key, value);
  }
  if (filters.page && filters.page > 1) params.set("page", String(filters.page));
  const text = params.toString();
  return text ? `?${text}` : "";
}

export const useOverview = () =>
  useQuery({
    queryKey: ["overview"],
    queryFn: ({ signal }) => getJson<Overview>("/api/overview", signal),
  });

export const useReports = () =>
  useQuery({
    queryKey: ["reports"],
    queryFn: ({ signal }) => getJson<ReportList>("/api/reports", signal),
  });

export const useReport = (kind: ReportKind, name: string) =>
  useQuery({
    queryKey: ["report", kind, name],
    queryFn: ({ signal }) => getJson<ReportOut>(`/api/reports/${kind}/${name}`, signal),
  });

export const useRuns = (page: number) =>
  useQuery({
    queryKey: ["runs", page],
    queryFn: ({ signal }) => getJson<RunPage>(`/api/runs${filterQuery({ page })}`, signal),
    placeholderData: keepPreviousData,
  });

export const useRun = (id: string) =>
  useQuery({
    queryKey: ["run", id],
    queryFn: ({ signal }) => getJson<RunDetail>(`/api/runs/${encodeURIComponent(id)}`, signal),
  });

export const useQuotes = (filters: QuoteFilters) =>
  useQuery({
    queryKey: ["quotes", filters],
    queryFn: ({ signal }) => getJson<QuotePage>(`/api/quotes${filterQuery(filters)}`, signal),
    placeholderData: keepPreviousData,
  });

export const useQuote = (id: string) =>
  useQuery({
    queryKey: ["quote", id],
    queryFn: ({ signal }) => getJson<QuoteDetail>(`/api/quotes/${encodeURIComponent(id)}`, signal),
  });

export const useEvaluation = () =>
  useQuery({
    queryKey: ["evaluation"],
    queryFn: ({ signal }) => getJson<Evaluation>("/api/evaluation", signal),
  });

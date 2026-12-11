import type { components } from "./schema";

type Schemas = components["schemas"];

export type Overview = Schemas["Overview"];
export type ReportList = Schemas["ReportList"];
export type ReportOut = Schemas["ReportOut"];
export type RunPage = Schemas["RunPage"];
export type RunSummary = Schemas["RunSummary"];
export type RunDetail = Schemas["RunDetail"];
export type QuotePage = Schemas["QuotePage"];
export type QuoteSummary = Schemas["QuoteSummary"];
export type QuoteDetail = Schemas["QuoteDetail"];
export type PairCheck = Schemas["PairCheck"];
export type Evaluation = Schemas["Evaluation"];
export type TaskOut = Schemas["TaskOut"];
export type Metrics = Schemas["Metrics"];
export type QuoteState = QuoteSummary["state"];
export type ReportKind = ReportOut["kind"];

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** GET a JSON document from this site's API. Errors carry the HTTP status. */
export async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    signal: signal ?? null,
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    let message = response.statusText || `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") message = body.detail;
    } catch {
      // Not JSON: keep the status text.
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

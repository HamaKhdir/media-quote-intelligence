import type { Evaluation, Overview, QuoteDetail, QuotePage, QuoteSummary } from "../api/client";

export const SCRIPT = 'Sanctions <script>alert("x")</script> are working';

export const quote = (over: Partial<QuoteSummary> = {}): QuoteSummary => ({
  id: 7,
  text: "We will defend every metre of our land",
  quote_type: "direct",
  speaker: "Volodymyr Zelensky",
  speaker_role: "President",
  publication: "BBC News - Europe",
  publication_date: "2026-12-01T10:00:00Z",
  article_title: "Zelensky speaks",
  article_url: "https://www.bbc.co.uk/news/articles/abc",
  state: "shown",
  ...over,
});

export const quotePage = (items: QuoteSummary[], over: Partial<QuotePage> = {}): QuotePage => ({
  total: items.length,
  page: 1,
  pages: 1,
  page_size: 50,
  counts: { shown: 2, duplicate: 1, superseded: 1, withdrawn: 0 },
  csv_url: "/quotes.csv",
  items,
  ...over,
});

export const quoteDetail = (over: Partial<QuoteDetail> = {}): QuoteDetail => ({
  ...quote(),
  source_id: 1,
  source_name: "BBC News",
  extraction_date: "2026-12-01T12:00:00Z",
  topic_tags: ["frontline"],
  paragraph_index: 3,
  char_start: 0,
  char_end: 38,
  article_sha256: "a".repeat(64),
  run_id: 5,
  llm_call_id: 9,
  last_verified_at: null,
  duplicate_method: null,
  checks: [
    { name: "V10", ok: true, detail: "Volodymyr Zelensky" },
    { name: "V2", ok: true, detail: "" },
    { name: "V1", ok: true, detail: "matches paragraph offsets and raw snapshot" },
  ],
  claim: null,
  kept: null,
  repeats: [],
  newer: null,
  overtaken: [],
  duplicate_checks: [],
  obsolescence_checks: [],
  last_reverification: null,
  ...over,
});

export const overview: Overview = {
  counts: { shown: 775, duplicate: 50, superseded: 20, withdrawn: 0 },
  quotes_today: 3,
  latest_report: "2026-12-07",
  last_run: null,
  spend_today_usd: 0.25,
  spend_all_time_usd: 0.75,
  daily_budget_usd: 1,
  activity: [
    { day: "2026-12-06", quotes: 0, published: 4, cost_usd: 0 },
    { day: "2026-12-07", quotes: 3, published: 2, cost_usd: 0.25 },
  ],
};

export const evaluation: Evaluation = {
  day: "2026-12-11",
  commit: "256a49ab0cc82467e602d96a4609edb90662cda3",
  gold_sha256: {},
  tasks: {
    passages: {
      items: 103,
      unknown_system_decision: 0,
      groups_match_sample: true,
      groups: { articles: { population: 2317, sampled: 103 } },
      raw: { tp: 22, fp: 12, fn: 15, tn: 54, precision: 0.647, recall: 0.595, precision_ci95: [0.48, 0.79], recall_ci95: [0.43, 0.74] },
      weighted: { tp: 22, fp: 12, fn: 15, tn: 54, precision: 0.647, recall: 0.595, precision_ci95: [0.48, 0.79], recall_ci95: [0.42, 0.74] },
      agreement: { items: 103, observed: 0.71, kappa: 0.46 },
      note: "Measures selection among the passages the code extracted.",
    },
  },
};

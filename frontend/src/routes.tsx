import type { RouteObject } from "react-router";

import { Layout } from "./components/Layout";
import { EvaluationPage } from "./pages/EvaluationPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { OverviewPage } from "./pages/OverviewPage";
import { QuotePage } from "./pages/QuotePage";
import { QuotesPage } from "./pages/QuotesPage";
import { ReportsPage } from "./pages/ReportsPage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";

export const routes: RouteObject[] = [
  {
    element: <Layout />,
    children: [
      { index: true, element: <OverviewPage /> },
      { path: "reports", element: <ReportsPage /> },
      {
        // The Markdown renderer is the largest dependency: load it only for reports.
        path: "reports/:kind/:name",
        lazy: async () => ({ Component: (await import("./pages/ReportPage")).ReportPage }),
      },
      { path: "quotes", element: <QuotesPage /> },
      { path: "quotes/:id", element: <QuotePage /> },
      { path: "runs", element: <RunsPage /> },
      { path: "runs/:id", element: <RunPage /> },
      { path: "evaluation", element: <EvaluationPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];

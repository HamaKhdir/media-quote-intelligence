import { Link } from "react-router";

import type { ReportKind, ReportList } from "../api/client";
import { useReports } from "../api/hooks";
import {
  Card,
  DownloadIcon,
  Empty,
  ErrorBox,
  PageHeader,
  Spinner,
} from "../components/ui";
import { formatDay, kilobytes, weekday } from "../lib/format";

const DOWNLOAD = { daily: "/reports", rebuilt: "/rebuilt" } as const;

function ReportRows({ kind, files }: { kind: ReportKind; files: ReportList["daily"] }) {
  if (files.length === 0) return <Empty>None yet.</Empty>;
  return (
    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
      {files.map((file) => (
        <li key={file.name} className="flex items-center gap-4 py-3">
          <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-indigo-50 text-center dark:bg-indigo-500/10">
            <span className="text-[0.65rem] leading-none font-semibold text-indigo-600 uppercase dark:text-indigo-300">
              {formatDay(file.name).split(" ")[1]}
            </span>
            <span className="text-base leading-none font-semibold text-indigo-700 dark:text-indigo-200">
              {file.name.slice(8)}
            </span>
          </div>
          <div className="min-w-0 flex-1">
            <Link
              to={`/reports/${kind}/${file.name}`}
              className="font-medium text-slate-900 hover:text-indigo-600 dark:text-white dark:hover:text-indigo-400"
            >
              {formatDay(file.name)}
            </Link>
            <div className="text-sm text-slate-500 dark:text-slate-400">
              {weekday(file.name)} · {kilobytes(file.size_bytes)}
            </div>
          </div>
          <a
            href={`${DOWNLOAD[kind]}/${file.name}.md`}
            className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-white"
            aria-label={`Download ${file.name}.md`}
          >
            <DownloadIcon /> .md
          </a>
        </li>
      ))}
    </ul>
  );
}

export function ReportsPage() {
  const { data, error, isPending } = useReports();
  return (
    <>
      <PageHeader
        title="Reports"
        description="One Markdown report per day: the statements of the last 14 days, grouped by topic, with what changed since yesterday."
      />
      {isPending ? (
        <Spinner />
      ) : error ? (
        <ErrorBox error={error} />
      ) : (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Daily reports" subtitle="Written on their own day">
            <ReportRows kind="daily" files={data.daily} />
          </Card>
          <Card
            title="Rebuilt reports of past days"
            subtitle={
              <>
                Made later from stored data with <code>quotes report --as-of DAY</code>
              </>
            }
          >
            <ReportRows kind="rebuilt" files={data.rebuilt} />
          </Card>
        </div>
      )}
    </>
  );
}

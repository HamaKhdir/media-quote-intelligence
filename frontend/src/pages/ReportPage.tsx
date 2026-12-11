import { Link, useParams } from "react-router";

import { useReport } from "../api/hooks";
import { Markdown } from "../components/Markdown";
import {
  Badge,
  buttonClass,
  Card,
  DownloadIcon,
  ErrorBox,
  linkClass,
  PageHeader,
  Spinner,
} from "../components/ui";
import { formatDay } from "../lib/format";
import { NotFoundPage } from "./NotFoundPage";

export function ReportPage() {
  const { kind = "", name = "" } = useParams();
  if (kind !== "daily" && kind !== "rebuilt") return <NotFoundPage />;
  return <Report kind={kind} name={name} />;
}

function Report({ kind, name }: { kind: "daily" | "rebuilt"; name: string }) {
  const { data, error, isPending } = useReport(kind, name);
  return (
    <>
      <PageHeader
        eyebrow={
          <Link to="/reports" className={linkClass}>
            ← All reports
          </Link>
        }
        title={/^\d{4}-\d{2}-\d{2}$/.test(name) ? formatDay(name) : name}
        description={
          <span className="flex items-center gap-2">
            <Badge tone={kind === "daily" ? "green" : "violet"}>
              {kind === "daily" ? "Daily report" : "Rebuilt from stored data"}
            </Badge>
          </span>
        }
        actions={
          data && (
            <a href={data.download_url} className={buttonClass}>
              <DownloadIcon /> Download .md
            </a>
          )
        }
      />
      {isPending ? (
        <Spinner label="Loading the report" />
      ) : error ? (
        <ErrorBox error={error} />
      ) : (
        <Card>
          <article className="mx-auto max-w-3xl py-4">
            <Markdown text={data.markdown} />
          </article>
        </Card>
      )}
    </>
  );
}

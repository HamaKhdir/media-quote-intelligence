import type { Metrics, TaskOut } from "../api/client";
import { useEvaluation } from "../api/hooks";
import { Badge, Card, cx, ErrorBox, PageHeader, Spinner, type Tone } from "../components/ui";
import { formatDay, integer, percent } from "../lib/format";

const TASKS: Record<string, { title: string; question: string }> = {
  articles: { title: "Articles", question: "Is this listed article relevant to the war?" },
  passages: { title: "Passages", question: "Is this passage a material quote?" },
  obsolescence: { title: "Obsolescence", question: "Does the newer quote make the older one obsolete?" },
  duplicates: { title: "Duplicates", question: "Do the two quotes report the same remark?" },
};

function kappaLabel(kappa: number | null | undefined): { text: string; tone: Tone } {
  if (kappa === null || kappa === undefined) return { text: "n/a", tone: "gray" };
  if (kappa >= 0.8) return { text: "almost perfect", tone: "green" };
  if (kappa >= 0.6) return { text: "substantial", tone: "green" };
  if (kappa >= 0.4) return { text: "moderate", tone: "amber" };
  if (kappa >= 0.2) return { text: "fair", tone: "amber" };
  return { text: "slight", tone: "red" };
}

/** A rate with its bounds drawn on a 0–100% track. */
function Rate({
  label,
  value,
  bounds,
}: {
  label: string;
  value: number | null | undefined;
  bounds: [number, number] | null | undefined;
}) {
  return (
    <div>
      <div className="flex items-baseline justify-between">
        <span className="text-sm font-medium text-slate-600 dark:text-slate-400">{label}</span>
        <span className="text-2xl font-semibold text-slate-900 tabular-nums dark:text-white">
          {percent(value)}
        </span>
      </div>
      <div className="relative mt-2 h-2 rounded-full bg-slate-200 dark:bg-slate-700">
        {bounds && (
          <div
            className="absolute inset-y-0 rounded-full bg-indigo-200 dark:bg-indigo-500/30"
            style={{ left: `${bounds[0] * 100}%`, width: `${(bounds[1] - bounds[0]) * 100}%` }}
          />
        )}
        {value !== null && value !== undefined && (
          <div
            className="absolute top-1/2 size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-indigo-600 shadow dark:border-slate-900"
            style={{ left: `${value * 100}%` }}
          />
        )}
      </div>
      <div className="mt-1 text-xs text-slate-500 tabular-nums dark:text-slate-400">
        {bounds ? `bounds ${percent(bounds[0])}–${percent(bounds[1])}` : "no bounds"}
      </div>
    </div>
  );
}

function Confusion({ m }: { m: Metrics }) {
  const cell = (label: string, value: number, good: boolean) => (
    <div
      className={cx(
        "rounded-lg p-2 text-center",
        good ? "bg-emerald-50 dark:bg-emerald-500/10" : "bg-rose-50 dark:bg-rose-500/10",
      )}
    >
      <div className="text-lg font-semibold tabular-nums">{integer(value)}</div>
      <div className="text-[0.7rem] text-slate-500 dark:text-slate-400">{label}</div>
    </div>
  );
  return (
    <div className="grid grid-cols-2 gap-2">
      {cell("system yes, gold yes", m.tp, true)}
      {cell("system yes, gold no", m.fp, false)}
      {cell("system no, gold yes", m.fn, false)}
      {cell("system no, gold no", m.tn, true)}
    </div>
  );
}

function TaskCard({ name, task }: { name: string; task: TaskOut }) {
  const info = TASKS[name] ?? { title: name, question: "" };
  const kappa = kappaLabel(task.agreement.kappa);
  return (
    <Card
      title={info.title}
      subtitle={info.question}
      action={<Badge>{task.items} items</Badge>}
    >
      <div className="grid gap-6 sm:grid-cols-2">
        <Rate label="Precision" value={task.weighted.precision} bounds={task.weighted.precision_ci95} />
        <Rate label="Recall" value={task.weighted.recall} bounds={task.weighted.recall_ci95} />
      </div>
      <div className="mt-6 grid gap-6 sm:grid-cols-2">
        <div>
          <div className="mb-2 text-xs font-medium tracking-wide text-slate-500 uppercase">
            Sample counts
          </div>
          <Confusion m={task.raw} />
        </div>
        <div className="space-y-3 text-sm">
          <div className="text-xs font-medium tracking-wide text-slate-500 uppercase">
            Two labellers, before adjudication
          </div>
          <div className="flex items-center justify-between">
            <span className="text-slate-500 dark:text-slate-400">Agreement</span>
            <span className="tabular-nums">{percent(task.agreement.observed)}</span>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-slate-500 dark:text-slate-400">Cohen's kappa</span>
            <span className="flex items-center gap-2 tabular-nums">
              {task.agreement.kappa?.toFixed(2) ?? "—"} <Badge tone={kappa.tone}>{kappa.text}</Badge>
            </span>
          </div>
          <div>
            <div className="mb-1 text-slate-500 dark:text-slate-400">Sample groups</div>
            <ul className="space-y-0.5 text-xs text-slate-600 dark:text-slate-400">
              {Object.entries(task.groups).map(([g, v]) => (
                <li key={g} className="flex justify-between">
                  <span>{g.replaceAll("_", " ")}</span>
                  <span className="tabular-nums">
                    {v.sampled} of {integer(v.population)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
      <p className="mt-5 border-t border-slate-100 pt-4 text-xs leading-5 text-slate-500 dark:border-slate-800 dark:text-slate-400">
        {task.note}
      </p>
    </Card>
  );
}

export function EvaluationPage() {
  const { data, error, isPending } = useEvaluation();
  return (
    <>
      <PageHeader
        title="Evaluation"
        description="Measured, not asserted: the pipeline's decisions compared with a hand-labelled gold set of 243 items, locked by hash before measuring. Rates are weighted by sample group; the bars show conservative bounds."
      />
      {isPending ? (
        <Spinner />
      ) : error ? (
        <ErrorBox error={error} />
      ) : (
        <>
          <div className="mb-6 flex flex-wrap gap-x-6 gap-y-1 text-sm text-slate-500 dark:text-slate-400">
            <span>
              Measured <span className="text-slate-900 dark:text-white">{formatDay(data.day)}</span>
            </span>
            <span>
              Code at{" "}
              <code className="font-mono text-slate-900 dark:text-white">{data.commit.slice(0, 12)}</code>
            </span>
            <span>No model is called when measuring</span>
          </div>
          <div className="grid gap-6 xl:grid-cols-2">
            {Object.entries(data.tasks).map(([name, task]) => (
              <TaskCard key={name} name={name} task={task} />
            ))}
          </div>
        </>
      )}
    </>
  );
}

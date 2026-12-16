import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import type { CatalogDatabase } from "../api";
import {
  aggregates,
  fieldsFor,
  findField,
  inputFields,
  operations,
  outputFields,
  previewPlan,
  unary,
  type Condition,
  type QueryPlan,
  type Stage,
} from "../builder";
import { display, numeric, operators, temporal } from "../resultData";
import { BuilderForm, SourcePicker, type Edit } from "./BuilderForms";
import { Dialog } from "./ResultTools";
import { Icon } from "./Icon";

export type VisualTab = { plan: QueryPlan; past: QueryPlan[]; future: QueryPlan[]; initial: QueryPlan };
export const visualTab = (plan: QueryPlan): VisualTab => ({ plan, initial: plan, past: [], future: [] });
export const revise = (tab: VisualTab, plan: QueryPlan) => ({
  ...tab,
  plan,
  past: [...tab.past.slice(-39), tab.plan],
  future: [],
});
type Props = {
  tab: VisualTab;
  sql: string;
  databases: CatalogDatabase[];
  maxRows: number;
  running: boolean;
  canSave: boolean;
  onChange: (tab: VisualTab) => void;
  onSave: () => void;
  onCopy: (sql: string) => void;
  onRun: (plan: QueryPlan, stage?: Stage) => void;
  onSource: () => void;
  onCatalog: () => void;
};
type Kind = ComponentProps<typeof Icon>["kind"];
function Chip({ children, onClick, title }: { children: ReactNode; onClick: () => void; title?: string }) {
  return (
    <button type="button" className="builder-chip" title={title} onClick={onClick}>
      {children}
      <Icon kind="down" />
    </button>
  );
}
function Add({ name, onClick, full }: { name: string; onClick: () => void; full?: boolean }) {
  return (
    <button type="button" className="builder-chip add" aria-label={name} title={name} onClick={onClick}>
      +{full ? " " + name : ""}
    </button>
  );
}
function Step({
  label,
  icon,
  stage,
  preview,
  children,
  color = "",
}: {
  label: string;
  icon: Kind;
  stage?: Stage;
  preview: (s: Stage) => void;
  children: ReactNode;
  color?: string;
}) {
  return (
    <section className={`builder-step ${color}`}>
      <span className="step-icon">
        <Icon kind={icon} />
      </span>
      <h3>{label}</h3>
      <div className="step-fields">{children}</div>
      {stage && (
        <button
          type="button"
          className="result-link step-preview"
          title={`Preview through ${label} · up to 10 rows`}
          aria-label={`Preview through ${label}`}
          onClick={() => preview(stage)}
        >
          <Icon kind="eye" />
        </button>
      )}
    </section>
  );
}

export function QueryBuilder({
  tab,
  sql,
  databases,
  maxRows,
  running,
  canSave,
  onChange,
  onSave,
  onCopy,
  onRun,
  onSource,
  onCatalog,
}: Props) {
  const [code, setCode] = useState(false),
    [copied, setCopied] = useState("");
  const [edit, setEdit] = useState<Edit | "pickJoin" | "more">();
  const [collapsed, setCollapsed] = useState(false);
  const { plan: q, past, future } = tab;
  const fields = fieldsFor(q),
    output = outputFields(q, fields);
  const lookup = (key: string) => findField(fields, key).name;
  const preview = (s: Stage) => onRun(previewPlan(q, s), s);
  const close = () => setEdit(undefined);
  const codeBox = useRef<HTMLPreElement>(null);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (
        !e.isComposing &&
        (e.ctrlKey || e.metaKey) &&
        e.key === "Enter" &&
        !running &&
        !document.querySelector("dialog[open],.modal-backdrop")
      ) {
        e.preventDefault();
        onRun(q);
      }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [q, onRun, running]);
  useEffect(() => setCopied(""), [sql]);
  const filter = (f: Condition, index: number, after = false) => (
    <Chip key={index} onClick={() => setEdit({ kind: after ? "having" : "filter", index })}>
      <code>{findField(after ? output : fields, f.key).name}</code> {operators[f.op].toLowerCase()}{" "}
      {f.value != null && <strong>{display(f.value)}</strong>}
    </Chip>
  );
  const calc = q.calculation;
  const formula =
    calc &&
    (unary(calc.op)
      ? `${operations[calc.op]}(${lookup(calc.left)})`
      : `${calc.op === "percent" ? "100 × " : ""}${lookup(calc.left)} ${calc.op === "percent" ? "/" : calc.op} ${calc.right ? lookup(calc.right) : calc.constant}`);
  return (
    <div className="visual-query">
      <div className="editor-toolbar">
        <div className="toolbar-group">
          <button type="button" className="button quiet small mobile-only-btn" onClick={onCatalog}>
            Catalog ({databases.length})
          </button>
          <div className="mode-toggle" role="group" aria-label="Worksheet view">
            <button
              type="button"
              className={code ? "mode-btn" : "mode-btn active"}
              aria-pressed={!code}
              onClick={() => {
                setCode(false);
                setCollapsed(false);
              }}
            >
              <Icon kind="builder" /> Builder
            </button>
            <button
              type="button"
              className={code ? "mode-btn active" : "mode-btn"}
              aria-pressed={code}
              onClick={() => {
                setCode(true);
                setCollapsed(false);
              }}
            >
              SQL
            </button>
          </div>
          <button type="button" className="button primary small" disabled={running} onClick={() => onRun(q)}>
            {running ? "Running…" : "▶ Run"}
          </button>
          {canSave && (
            <button type="button" className="button quiet small" onClick={onSave}>
              Save
            </button>
          )}
        </div>
        <div className="toolbar-group">
          <span className="hint tiny">Read-only</span>
          <button
            type="button"
            className="result-link"
            aria-expanded={!collapsed}
            onClick={() => setCollapsed(!collapsed)}
          >
            {collapsed ? "Show query" : "Collapse"}
          </button>
        </div>
      </div>
      {!collapsed &&
        (code ? (
          <div className="generated-query">
            <div className="result-tools">
              <strong>Generated SQL</strong>
              <button
                type="button"
                className="result-link result-end"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(sql);
                    setCopied("Copied");
                  } catch {
                    window.getSelection()?.selectAllChildren(codeBox.current!);
                    setCopied("Selected · use Ctrl/Cmd+C");
                  }
                }}
              >
                {copied || "Copy SQL"}
              </button>
              <button type="button" className="button small quiet" onClick={() => onCopy(sql)}>
                Edit a copy
              </button>
            </div>
            <pre ref={codeBox}>{sql}</pre>
          </div>
        ) : (
          <>
            <fieldset disabled={running} className="builder-steps" aria-label="Query steps">
              <Step label="Data" icon="table" stage="data" preview={preview}>
                <Chip onClick={onSource} title="Start a new visual query from a different source">
                  <span>
                    {q.source.databaseName} / {q.source.namespace.join(" / ")} /
                  </span>
                  <strong>{q.source.name}</strong>
                </Chip>
                <button type="button" className="result-link" onClick={() => setEdit({ kind: "fields" })}>
                  <Icon kind="columns" />
                  {q.fields.length} fields
                </button>
                {!q.join && (
                  <button type="button" className="result-link" onClick={() => setEdit("pickJoin")}>
                    <Icon kind="join" />
                    Join
                  </button>
                )}
              </Step>
              {q.join && (
                <Step
                  label={q.join.kind === "left" ? "Left join" : "Inner join"}
                  icon="join"
                  stage="join"
                  preview={preview}
                >
                  <Chip onClick={() => setEdit({ kind: "join", table: q.join?.table })}>
                    {q.join.table.name} <span>on</span> {q.join.left} = {q.join.right}
                  </Chip>
                </Step>
              )}
              {calc && (
                <Step label="Calculate" icon="fx" stage="calculation" preview={preview} color="formula">
                  <Chip onClick={() => setEdit({ kind: "calculation" })}>
                    {calc.name} <span>=</span> {formula}
                  </Chip>
                </Step>
              )}
              <Step label="Filter" icon="filter" stage="filter" preview={preview} color="conditions">
                {q.filters.map((f, i) => filter(f, i))}
                <Add name="Add filter" full={!q.filters.length} onClick={() => setEdit({ kind: "filter" })} />
              </Step>
              <Step
                label="Summarize"
                icon="sum"
                stage={q.measures.length ? "summary" : undefined}
                preview={preview}
                color="metrics"
              >
                {q.measures.map((m, i) => (
                  <Chip key={i} onClick={() => setEdit({ kind: "measure", index: i })}>
                    {aggregates[m.fn]} {m.field && <code>{lookup(m.field)}</code>}
                  </Chip>
                ))}
                <Add name="Add measure" full={!q.measures.length} onClick={() => setEdit({ kind: "measure" })} />
              </Step>
              {!!q.measures.length && (
                <Step
                  label="Group by"
                  icon="group"
                  stage={q.groups.length ? "groups" : undefined}
                  preview={preview}
                  color="metrics"
                >
                  {q.groups.map((k) => (
                    <Chip key={k} onClick={() => setEdit({ kind: "groups" })}>
                      <code>{lookup(k)}</code>
                    </Chip>
                  ))}
                  <Add name="Choose groups" full={!q.groups.length} onClick={() => setEdit({ kind: "groups" })} />
                </Step>
              )}
              {!!q.having.length && (
                <Step label="Keep groups" icon="filter" stage="having" preview={preview} color="conditions">
                  {q.having.map((f, i) => filter(f, i, true))}
                  <Add name="Add group filter" onClick={() => setEdit({ kind: "having" })} />
                </Step>
              )}
              <Step label="Sort by" icon="order" stage="sort" preview={preview} color="ordering">
                {q.sort ? (
                  <Chip onClick={() => setEdit({ kind: "sort" })}>
                    {findField(output, q.sort.key).name} {q.sort.desc ? "↓" : "↑"}
                  </Chip>
                ) : (
                  <Add full name="Add sort" onClick={() => setEdit({ kind: "sort" })} />
                )}
                <span className="result-tools">
                  {q.limit != null ? (
                    <>
                      <span className="hint tiny">Limit</span>
                      <Chip onClick={() => setEdit({ kind: "limit" })}>{q.limit} rows</Chip>
                      <button
                        type="button"
                        className="result-link"
                        onClick={() => onChange(revise(tab, { ...q, limit: undefined }))}
                      >
                        Remove limit
                      </button>
                    </>
                  ) : (
                    <>
                      <Add full name="Add limit" onClick={() => setEdit({ kind: "limit" })} />
                      <span className="hint tiny">No SQL limit · Grid loads up to {maxRows.toLocaleString()} rows</span>
                    </>
                  )}
                </span>
              </Step>
            </fieldset>
            <div className="result-tools builder-bottom">
              <button className="result-link" disabled={running} onClick={() => setEdit("more")}>
                + Add step
              </button>
              <button
                className="result-link"
                title="Undo"
                aria-label="Undo change"
                disabled={!past.length || running}
                onClick={() =>
                  onChange({ ...tab, plan: past.at(-1)!, past: past.slice(0, -1), future: [q, ...future] })
                }
              >
                <Icon kind="undo" />
              </button>
              <button
                className="result-link"
                title="Redo"
                aria-label="Redo change"
                disabled={!future.length || running}
                onClick={() => onChange({ ...tab, plan: future[0], past: [...past, q], future: future.slice(1) })}
              >
                <Icon kind="redo" />
              </button>
              <button
                className="result-link"
                disabled={running || tab.initial === q}
                onClick={() => onChange(revise(tab, tab.initial))}
              >
                Reset
              </button>
              {q.measures.length > 0 && !q.having.length && (
                <button
                  className="result-link result-end"
                  disabled={running}
                  onClick={() => setEdit({ kind: "having" })}
                >
                  + Filter groups
                </button>
              )}
            </div>
          </>
        ))}
      {edit === "more" && (
        <Dialog title="Add a step" close={close}>
          <div className="builder-sources">
            {!q.join && (
              <button className="result-link" onClick={() => setEdit("pickJoin")}>
                <Icon kind="join" />
                Join another table
              </button>
            )}
            {!calc && (
              <button
                className="result-link"
                disabled={!inputFields(q).some((f) => numeric(f.type) || temporal(f.type))}
                onClick={() => setEdit({ kind: "calculation" })}
              >
                <Icon kind="fx" />
                Calculated column
              </button>
            )}
            <button className="result-link" onClick={() => setEdit({ kind: "filter" })}>
              <Icon kind="filter" />
              Filter rows
            </button>
            <button className="result-link" onClick={() => setEdit({ kind: "measure" })}>
              <Icon kind="sum" />
              Add measure
            </button>
            {!!q.measures.length && (
              <button className="result-link" onClick={() => setEdit({ kind: "having" })}>
                <Icon kind="filter" />
                Filter groups
              </button>
            )}
          </div>
        </Dialog>
      )}
      {edit === "pickJoin" && (
        <SourcePicker
          title="Join a table or view"
          databases={databases}
          pick={(table) => setEdit({ kind: "join", table })}
          close={close}
        />
      )}
      {edit && typeof edit === "object" && (
        <BuilderForm
          {...{ q, edit, maxRows, close }}
          chooseTable={() => setEdit("pickJoin")}
          apply={(next) => {
            onChange(revise(tab, next));
            close();
          }}
        />
      )}
    </div>
  );
}

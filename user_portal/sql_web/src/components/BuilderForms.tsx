import { useState, type ReactNode } from "react";
import { executeQuery, type CatalogDatabase, type QueryColumn } from "../api";
import {
  aggregates,
  allowedOps,
  catalogSources,
  compatible,
  compile,
  fieldsFor,
  findField,
  inputFields,
  loadSource,
  measureKey,
  operations,
  outputFields,
  reconcile,
  reference,
  renameCalculation,
  unary,
  valueQuery,
  type Calculation,
  type Condition,
  type Field,
  type Measure,
  type QueryPlan,
  type Source,
} from "../builder";
import { canRepresent, display, numeric, operators, temporal, textual, type Filter } from "../resultData";
import { Dialog } from "./ResultTools";
import { Icon } from "./Icon";

export function SourcePicker({
  databases,
  title,
  pick,
  close,
}: {
  databases: CatalogDatabase[];
  title: string;
  pick: (source: Source) => void;
  close: () => void;
}) {
  const [search, setSearch] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const tables = catalogSources(databases).filter((t) =>
    [t.databaseName, ...t.namespace, t.name].join(".").toLowerCase().includes(search.toLowerCase()),
  );
  return (
    <Dialog title={title} close={close}>
      <input
        type="search"
        aria-label="Find a table or view"
        placeholder="Find a table or view…"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      {error && (
        <p role="alert" className="alert error">
          {error}
        </p>
      )}
      {busy && <p role="status">Loading columns…</p>}
      <div className="builder-sources">
        {tables.map((t) => (
          <button
            type="button"
            className="result-link"
            key={reference(t)}
            disabled={busy}
            onClick={async (e) => {
              const trigger = e.currentTarget;
              setBusy(true);
              setError("");
              try {
                const source = await loadSource(t);
                if (trigger.isConnected) pick(source);
              } catch (e) {
                setError(e instanceof Error ? e.message : "Unable to load columns.");
              } finally {
                setBusy(false);
              }
            }}
          >
            <Icon kind="table" />
            <span>
              <strong>{t.name}</strong>
              <small>
                {t.databaseName} / {t.namespace.join(" / ")} · {t.kind}
              </small>
            </span>
          </button>
        ))}
        {!tables.length && <p className="hint">No matching tables or views in this environment.</p>}
      </div>
    </Dialog>
  );
}

export type Edit = {
  kind: "filter" | "having" | "fields" | "groups" | "measure" | "sort" | "limit" | "join" | "calculation";
  index?: number;
  table?: Source;
};
type Props = {
  q: QueryPlan;
  edit: Edit;
  maxRows: number;
  close: () => void;
  apply: (q: QueryPlan) => void;
  chooseTable: () => void;
};

function setItem<T>(list: T[], i: number | undefined, value?: T) {
  const copy = list.slice();
  if (value === undefined) copy.splice(i!, 1);
  else copy[i ?? copy.length] = value;
  return copy;
}

function FieldSelect({
  label,
  name,
  fields,
  value,
  onChange,
}: {
  label: string;
  name: string;
  fields: Field[];
  value: string;
  onChange?: (key: string) => void;
}) {
  return (
    <label>
      {label}
      <select
        name={name}
        required
        {...(onChange ? { value, onChange: (e) => onChange(e.target.value) } : { defaultValue: value })}
      >
        {fields.map((f) => (
          <option key={f.key} value={f.key}>
            {f.name} · {f.type}
          </option>
        ))}
      </select>
    </label>
  );
}

function PickFields({ fields, selected, group }: { fields: Field[]; selected: string[]; group: boolean }) {
  const [keys, setKeys] = useState(selected);
  return (
    <>
      <p className="hint">
        {group
          ? "Choose multiple fields to group by their combination. Clear all for a single total."
          : "Used in detail rows and drill-downs. Summaries show group keys and measures."}
      </p>
      <div className="result-tools">
        <button type="button" className="result-link" onClick={() => setKeys(fields.map((f) => f.key))}>
          Select all
        </button>
        <button type="button" className="result-link" onClick={() => setKeys([])}>
          Clear
        </button>
        <small>{keys.length} selected</small>
      </div>
      <fieldset className="key-picker">
        <legend>{group ? "Group keys" : "Detail columns"}</legend>
        <div className="result-tools">
          {fields.map((f) => (
            <label key={f.key} title={f.type}>
              <input
                type="checkbox"
                name="key"
                value={f.key}
                checked={keys.includes(f.key)}
                onChange={(e) => setKeys(e.target.checked ? [...keys, f.key] : keys.filter((k) => k !== f.key))}
              />
              {f.name}
            </label>
          ))}
        </div>
      </fieldset>
    </>
  );
}

function TextValue({ q, field, initial }: { q: QueryPlan; field: Field; initial: string }) {
  const [value, setValue] = useState(initial);
  const [choices, setChoices] = useState<string[]>();
  const [loading, setLoading] = useState(false),
    [error, setError] = useState("");
  async function load() {
    setLoading(true);
    setError("");
    try {
      const result = await executeQuery(await valueQuery(q, field.key));
      if (!result.rows || result.status !== "success") throw Error(result.error || "Unable to load values.");
      setChoices(
        result.rows
          .map((row) => String(row[0]))
          .filter((v) => canRepresent(field.type, v))
          .sort(),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Unable to load values.");
    } finally {
      setLoading(false);
    }
  }
  return (
    <>
      <label>
        Value
        <input
          name="value"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="Enter text or choose a value"
          spellCheck={false}
        />
      </label>
      {!choices ? (
        <div className="result-tools">
          <button className="result-link" type="button" disabled={loading} onClick={load}>
            {loading ? "Loading values…" : "Load values"}
          </button>
          <small>Query up to 25 distinct values from the full column</small>
        </div>
      ) : (
        <div className="builder-values result-tools" aria-label="Column values" role="group">
          {choices.map((v) => (
            <button
              type="button"
              key={v}
              title={display(v)}
              aria-pressed={value === v}
              onClick={() => setValue(v)}
              className="result-link"
            >
              {display(v)}
            </button>
          ))}
          {!choices.length && <small>No usable values returned.</small>}
        </div>
      )}
      {error && (
        <p role="alert" className="alert error">
          {error}
        </p>
      )}
    </>
  );
}
function FilterForm({ q, fields, old, after }: { q: QueryPlan; fields: Field[]; old?: Condition; after: boolean }) {
  const [key, setKey] = useState(old?.key ?? fields[0].key);
  const field = findField(fields, key),
    ops = allowedOps(field.type);
  const [op, setOp] = useState<Filter["op"]>(old?.op ?? ops[0]);
  const needsValue = op !== "nil" && op !== "present";
  return (
    <>
      <FieldSelect
        name="key"
        label={after ? "Measure" : "Column"}
        fields={fields}
        value={key}
        onChange={(k) => {
          setKey(k);
          setOp(allowedOps(findField(fields, k).type)[0]);
        }}
      />
      <label>
        Condition
        <select name="op" value={op} onChange={(e) => setOp(e.target.value as Filter["op"])}>
          {ops.map((k) => (
            <option key={k} value={k}>
              {operators[k]}
            </option>
          ))}
        </select>
      </label>
      {needsValue &&
        (textual(field.type) ? (
          <TextValue key={key} q={q} field={field} initial={key === old?.key ? (old.value ?? "") : ""} />
        ) : (
          <label key={key}>
            Value
            {field.type === "BOOLEAN" ? (
              <select name="value" defaultValue={old?.value}>
                <option>true</option>
                <option>false</option>
              </select>
            ) : (
              <input
                name="value"
                type={field.type === "DATE" ? "date" : "text"}
                defaultValue={key === old?.key ? old.value : ""}
                inputMode={numeric(field.type) ? "decimal" : undefined}
                placeholder={temporal(field.type) ? "ISO date or time" : field.type}
                spellCheck={false}
              />
            )}
          </label>
        ))}
      <p className="hint">
        {after ? "Keep matching groups after summarizing (HAVING)." : "Filter source rows before grouping (WHERE)."} All
        conditions must match.
      </p>
    </>
  );
}

function MeasureForm({ fields, old }: { fields: Field[]; old?: Measure }) {
  const [fn, setFn] = useState<Measure["fn"]>(old?.fn ?? "count");
  const eligible = fn === "distinct" ? fields : fields.filter((f) => numeric(f.type));
  return (
    <>
      <label>
        Measure
        <select name="fn" value={fn} onChange={(e) => setFn(e.target.value as Measure["fn"])}>
          {Object.entries(aggregates).map(([v, label]) => (
            <option
              key={v}
              value={v}
              disabled={!["count", "distinct"].includes(v) && !fields.some((f) => numeric(f.type))}
            >
              {label}
            </option>
          ))}
        </select>
      </label>
      {fn !== "count" && (
        <FieldSelect name="field" key={fn} label="Column" fields={eligible} value={old?.field ?? eligible[0]?.key} />
      )}
      <p className="hint">
        Row count includes every matching row. Other measures skip NULLs. Averages are rounded to two decimals.
      </p>
    </>
  );
}

function JoinForm({
  source,
  table,
  old,
  choose,
}: {
  source: Source;
  table: Source;
  old: QueryPlan["join"];
  choose: () => void;
}) {
  const same = old && reference(old.table) === reference(table);
  const common = source.columns.find((a) => table.columns.some((b) => a.name === b.name && compatible(a.type, b.type)));
  const [left, setLeft] = useState(same ? old.left : (common?.name ?? source.columns[0].name));
  const key = source.columns.find((c) => c.name === left)!;
  const matches = table.columns.filter((c) => compatible(c.type, key.type));
  const options = (columns: QueryColumn[]) =>
    columns.map((c) => (
      <option key={c.name} value={c.name}>
        {c.name} · {c.type}
      </option>
    ));
  return (
    <>
      <div className="result-tools">
        <strong>{[table.databaseName, ...table.namespace, table.name].join(".")}</strong>
        <button className="result-link" type="button" onClick={choose}>
          Change table
        </button>
      </div>
      <label>
        Join type
        <select name="kind" defaultValue={old?.kind}>
          <option value="left">Left · keep all source rows</option>
          <option value="inner">Inner · matching rows only</option>
        </select>
      </label>
      <label>
        Source key · {source.name}
        <select name="left" value={left} onChange={(e) => setLeft(e.target.value)}>
          {options(source.columns)}
        </select>
      </label>
      <label>
        Matching key · {table.name}
        <select required key={left} name="right" defaultValue={same && old.left === left ? old.right : left}>
          {options(matches)}
        </select>
      </label>
      {!matches.length && <p role="alert">No compatible columns for {left}.</p>}
      <p className="hint">
        Multiple matches repeat a source row. Preview the join before summarizing. Joined fields start with joined_.
      </p>
    </>
  );
}

function CalculationForm({ fields, old }: { fields: Field[]; old?: Calculation }) {
  const nums = fields.filter((f) => numeric(f.type)),
    dates = fields.filter((f) => temporal(f.type));
  const [op, setOp] = useState<Calculation["op"]>(
    old?.op ?? (nums.length ? "/" : dates[0]?.type === "DATE" ? "month" : "hour"),
  );
  const [other, setOther] = useState(old?.right ?? "");
  const valid = (v: Calculation["op"]) =>
    unary(v) ? dates.filter((f) => (v === "hour" ? f.type !== "DATE" : f.type !== "TIME")) : nums;
  return (
    <>
      <label>
        Column name
        <input
          required
          name="name"
          maxLength={100}
          defaultValue={old?.name}
          placeholder="New column"
          spellCheck={false}
        />
      </label>
      <label>
        Calculation
        <select name="op" value={op} onChange={(e) => setOp(e.target.value as Calculation["op"])}>
          {(Object.keys(operations) as Calculation["op"][]).map((k) => (
            <option key={k} value={k} disabled={!valid(k).length}>
              {operations[k]}
            </option>
          ))}
        </select>
      </label>
      <FieldSelect
        label="Input column"
        name="left"
        fields={valid(op)}
        key={op}
        value={old?.left ?? valid(op)[0]?.key}
      />
      {!unary(op) && (
        <>
          <label>
            Second value
            <select name="right" value={other} onChange={(e) => setOther(e.target.value)}>
              <option value="">A number</option>
              {nums.map((f) => (
                <option key={f.key} value={f.key}>
                  {f.name}
                </option>
              ))}
            </select>
          </label>
          {!other && (
            <label>
              Number
              <input required name="constant" inputMode="decimal" defaultValue={old?.constant} />
            </label>
          )}
        </>
      )}
      <p className="hint">This column exists only in this query. Division by zero returns NULL.</p>
    </>
  );
}

export function BuilderForm({ q, edit, maxRows, close, apply, chooseTable }: Props) {
  const [error, setError] = useState("");
  const [pending, setPending] = useState<{ next: QueryPlan; removed: string[] }>();
  const { kind, index, table } = edit;
  const fields = fieldsFor(q),
    outputs = outputFields(q, fields);
  const titles = {
    fields: "Detail columns",
    groups: "Group by",
    filter: "Filter rows",
    having: "Filter groups",
    measure: "Summarize",
    sort: "Sort results",
    limit: "Row limit",
    join: "Join data",
    calculation: "Calculated column",
  };
  const removable =
    index != null ||
    (kind === "limit" && q.limit != null) ||
    (kind === "sort" && q.sort) ||
    (kind === "join" && q.join) ||
    (kind === "calculation" && q.calculation);
  function commit(data?: FormData) {
    const read = (k: string) => String(data?.get(k) ?? "");
    let n = { ...q };
    try {
      switch (kind) {
        case "fields":
        case "groups":
          n[kind] = data!.getAll("key").map(String);
          if (kind === "fields" && !n.fields.length) throw Error("Choose at least one detail column.");
          break;
        case "measure": {
          const fn = read("fn") as Measure["fn"];
          const measure = data ? { fn, field: read("field") || undefined } : undefined;
          n.measures = setItem(q.measures, index, measure);
          if (measure && index != null) {
            const key = measureKey(q.measures[index]),
              replacement = measureKey(measure);
            n.having = q.having.map((f) => (f.key === key ? { ...f, key: replacement } : f));
            if (q.sort?.key === key) n.sort = { ...q.sort, key: replacement };
          }
          break;
        }
        case "filter":
        case "having": {
          const key = kind === "filter" ? "filters" : "having";
          n[key] = setItem(
            q[key],
            index,
            data
              ? {
                  key: read("key"),
                  op: read("op") as Filter["op"],
                  value: data.has("value") ? read("value") : undefined,
                }
              : undefined,
          );
          break;
        }
        case "sort":
          n.sort = data ? { key: read("field"), desc: read("direction") === "desc" } : undefined;
          break;
        case "limit":
          n.limit = read("limit") ? Number(read("limit")) : undefined;
          break;
        case "join":
          n.join = data
            ? { table: table!, kind: read("kind") as "left" | "inner", left: read("left"), right: read("right") }
            : undefined;
          if (n.join && (!q.join || reference(q.join.table) !== reference(n.join.table))) {
            n.fields = [
              ...n.fields.filter((k) => !k.startsWith("j:")),
              ...n.join.table.columns.map((c) => "j:" + c.name),
            ];
          }
          break;
        case "calculation":
          if (data && q.calculation) n = renameCalculation(q, read("name").trim());
          n.calculation = data
            ? {
                name: read("name").trim(),
                left: read("left"),
                op: read("op") as Calculation["op"],
                right: read("right") || undefined,
                constant: read("constant") || undefined,
              }
            : undefined;
          if (n.calculation && !q.calculation) n.fields = [...n.fields, "c:" + n.calculation.name];
          break;
      }
      const updated = reconcile(n);
      compile(updated);
      const removed = [
        n.calculation && !updated.calculation && "calculated column",
        n.measures.length > updated.measures.length && "measures",
        n.filters.length > updated.filters.length && "row filters",
        n.having.length > updated.having.length && "group filters",
        n.groups.length > updated.groups.length && "grouping",
        n.sort && !updated.sort && "sorting",
      ].filter((s): s is string => !!s);
      if (removed.length) {
        setPending({ next: updated, removed });
        return;
      }
      apply(updated);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Check these values.");
    }
  }
  if (pending)
    return (
      <Dialog title="Review dependent steps" close={close}>
        <p>
          This change also removes dependent steps including {pending.removed.join(", ")}. Undo restores them together.
        </p>
        <div className="result-tools">
          <button className="result-link result-end" onClick={close}>
            Cancel
          </button>
          <button className="button small primary" onClick={() => apply(pending.next)}>
            Apply changes
          </button>
        </div>
      </Dialog>
    );
  return (
    <Dialog title={titles[kind]} close={close}>
      <form
        className="result-stack builder-form"
        aria-label={titles[kind]}
        onSubmit={(e) => {
          e.preventDefault();
          commit(new FormData(e.currentTarget));
        }}
      >
        {(kind === "fields" || kind === "groups") && (
          <PickFields fields={fields} selected={q[kind]} group={kind === "groups"} />
        )}
        {(kind === "filter" || kind === "having") && (
          <FilterForm
            q={q}
            fields={kind === "filter" ? fields : outputs.filter((f) => f.key.startsWith("m:"))}
            after={kind === "having"}
            old={index == null ? undefined : q[kind === "filter" ? "filters" : "having"][index]}
          />
        )}
        {kind === "measure" && <MeasureForm fields={fields} old={index == null ? undefined : q.measures[index]} />}
        {kind === "join" && table && <JoinForm source={q.source} table={table} old={q.join} choose={chooseTable} />}
        {kind === "calculation" && <CalculationForm fields={inputFields(q)} old={q.calculation} />}
        {kind === "limit" && (
          <label>
            Maximum rows after sorting
            <input name="limit" type="number" min={1} max={maxRows} placeholder="No limit" defaultValue={q.limit} />
          </label>
        )}
        {kind === "sort" && (
          <>
            <FieldSelect name="field" label="Sort by" fields={outputs} value={q.sort?.key ?? outputs[0].key} />
            <label>
              Order
              <select name="direction" defaultValue={q.sort?.desc === false ? "asc" : "desc"}>
                <option value="desc">Descending</option>
                <option value="asc">Ascending</option>
              </select>
            </label>
          </>
        )}
        {error && (
          <p className="alert error" role="alert">
            {error}
          </p>
        )}
        <div className="result-tools">
          {removable && (
            <button type="button" className="result-link" onClick={() => commit()}>
              Remove
            </button>
          )}
          <button type="button" className="result-link result-end" onClick={close}>
            Cancel
          </button>
          <button className="button small primary" type="submit">
            Apply
          </button>
        </div>
      </form>
    </Dialog>
  );
}

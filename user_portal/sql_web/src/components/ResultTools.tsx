import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  canRepresent,
  display,
  equality,
  identifier,
  literal,
  matches,
  numeric,
  operators,
  predicate,
  temporal,
  temporalKey,
  textual,
  type Filter,
  type Result,
} from "../resultData";
import { Icon } from "./Icon";

export function Dialog({ title, children, close }: { title: string; children: ReactNode; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = ref.current!;
    if (node.showModal) node.showModal();
    else node.open = true;
    return () => node.close?.();
  }, []);
  return (
    <dialog
      className="value-dialog"
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div className="result-stack">
        <div className="result-tools">
          <h2>{title}</h2>
          <button className="result-link result-end" onClick={close}>
            Close
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

export function CellActions({
  result,
  addToQuery,
  ids,
  column,
  row,
  close,
  apply,
  profile,
  expanded,
}: {
  result: Result;
  ids: number[];
  column: number;
  row: number;
  close: () => void;
  apply: (filter: Filter) => void;
  addToQuery?: (filter: Filter) => void;
  profile: () => void;
  expanded: boolean;
}) {
  const { name, type } = result.columns[column];
  const value = result.rows[row][column];
  const [op, setOp] = useState<Filter["op"]>(value == null ? "nil" : "eq");
  const [input, setInput] = useState(String(value ?? ""));
  const [copied, setCopied] = useState("");
  const ordered = numeric(type) || temporal(type);
  const quick: Filter[] =
    value == null
      ? [
          { column, op: "nil" },
          { column, op: "present" },
        ]
      : [equality(column, value), { column, op: "ne", value }];
  if (value != null && ordered) quick.push({ column, op: "ge", value }, { column, op: "le", value });
  const noInput = op === "nil" || op === "present";
  const valid =
    noInput ||
    ((!numeric(type) || (/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(input) && Number.isFinite(Number(input)))) &&
      (!temporal(type) || temporalKey(input, type) != null));
  const custom: Filter = { column, op, value: noInput ? undefined : type === "BOOLEAN" ? input === "true" : input };
  const count = (f: Filter) => ids.filter((i) => matches(result.rows[i], f, result.columns)).length;
  return (
    <Dialog title={name} close={close}>
      <div className="result-tools">
        <span className="hint">{type}</span>
        <button className="result-link" onClick={profile}>
          Profile {name}
        </button>
        {value != null && (
          <button
            className="result-link result-end"
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(String(value));
                setCopied("Copied");
              } catch {
                setCopied("Select the value to copy");
              }
            }}
          >
            {copied || "Copy value"}
          </button>
        )}
      </div>
      <pre className="view-sql-box" style={{ maxHeight: expanded ? "45dvh" : "90px" }}>
        {display(value)}
      </pre>
      <div className="filter-quick">
        {quick.map((f) => (
          <button key={f.op} onClick={() => apply(f)}>
            <span>
              {f.op === "eq" ? "Keep only" : operators[f.op]} {f.value != null && display(f.value)}
            </span>
            <small>{count(f)} rows</small>
          </button>
        ))}
      </div>
      <form
        className="result-tools"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) apply(custom);
        }}
      >
        <select aria-label="Condition" value={op} onChange={(e) => setOp(e.target.value as Filter["op"])}>
          {(Object.keys(operators) as Filter["op"][])
            .filter((k) =>
              ["contains", "starts"].includes(k)
                ? textual(type)
                : ["gt", "ge", "lt", "le"].includes(k)
                  ? ordered
                  : true,
            )
            .map((k) => (
              <option key={k} value={k}>
                {operators[k]}
              </option>
            ))}
        </select>
        {!noInput &&
          (type === "BOOLEAN" ? (
            <select aria-label="Filter value" value={input || "false"} onChange={(e) => setInput(e.target.value)}>
              <option>false</option>
              <option>true</option>
            </select>
          ) : (
            <input
              aria-label="Filter value"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={type}
            />
          ))}
        <button className="button small primary" disabled={!valid}>
          {addToQuery ? "Filter loaded rows" : "Apply"} · {valid ? count(custom) : "invalid"}
        </button>
        {addToQuery && (
          <button
            type="button"
            className="button small quiet"
            disabled={!valid || !canRepresent(type, custom.value)}
            onClick={() => addToQuery(custom)}
          >
            Add to query
          </button>
        )}
      </form>
    </Dialog>
  );
}

export type Layout = { order: number[]; hidden: number[]; pin: number | null; widths: Record<number, number> };
const minWidth = 112;
const maxWidth = 550;

export function ColumnResizeHandle({
  name,
  width,
  resize,
}: {
  name: string;
  width?: number;
  resize: (width?: number) => void;
}) {
  const drag = useRef<{ id: number; x: number; width: number } | null>(null);
  const adjust = (value: number) => resize(Math.min(maxWidth, Math.max(minWidth, Math.round(value))));
  return (
    <button
      type="button"
      className="column-resizer"
      aria-label={`Resize ${name}`}
      aria-description={`${width == null ? "Automatic width" : `${width} pixels`}. Use left and right arrows to resize or Enter to restore automatic width.`}
      title="Drag to resize · Double-click for automatic width"
      onPointerDown={(e) => {
        if (e.button !== 0 || drag.current) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { id: e.pointerId, x: e.clientX, width: e.currentTarget.closest("th")!.offsetWidth };
      }}
      onPointerMove={(e) => {
        const start = drag.current;
        if (start && start.id === e.pointerId) adjust(start.width + e.clientX - start.x);
      }}
      onLostPointerCapture={() => {
        drag.current = null;
      }}
      onDoubleClick={() => resize()}
      onClick={(e) => {
        if (e.detail === 0) resize();
      }}
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const step = e.shiftKey ? 1 : 10;
        adjust(e.currentTarget.closest("th")!.offsetWidth + (e.key === "ArrowRight" ? step : -step));
      }}
    />
  );
}

export function moveColumn(layout: Layout, from: number, to: number) {
  const order = layout.order.filter((c) => c !== from);
  order.splice(to, 0, from);
  return { ...layout, order, pin: order[0] === layout.pin ? layout.pin : null };
}

export function Columns({
  result,
  layout,
  setLayout,
  resize,
  reset,
}: {
  result: Result;
  layout: Layout;
  setLayout: (layout: Layout) => void;
  resize: (column: number, width: number) => void;
  reset: () => void;
}) {
  const [search, setSearch] = useState("");
  const { order, hidden, pin, widths } = layout;
  return (
    <>
      <input
        type="search"
        aria-label="Search columns"
        placeholder="Find column or type"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      {order.map((c, i) => {
        const col = result.columns[c],
          off = hidden.includes(c);
        if (!`${col.name} ${col.type}`.toLowerCase().includes(search.toLowerCase())) return null;
        return (
          <div key={c} className="column-option">
            <label>
              <input
                type="checkbox"
                checked={!off}
                disabled={!off && hidden.length === order.length - 1}
                onChange={() =>
                  setLayout({
                    ...layout,
                    hidden: off ? hidden.filter((k) => k !== c) : [...hidden, c],
                    pin: pin === c ? null : pin,
                  })
                }
              />
              <span title={col.name}>{col.name}</span>
            </label>
            <button
              className="result-link"
              aria-label={`${pin === c ? "Unpin" : "Pin"} ${col.name}`}
              aria-pressed={pin === c}
              disabled={off}
              onClick={() => setLayout({ ...moveColumn(layout, c, 0), pin: pin === c ? null : c })}
            >
              <Icon kind="pin" />
            </button>
            <button
              className="result-link"
              aria-label={`Move ${col.name} left`}
              disabled={!i}
              onClick={() => setLayout(moveColumn(layout, c, i - 1))}
            >
              ↑
            </button>
            <button
              className="result-link"
              aria-label={`Move ${col.name} right`}
              disabled={i === order.length - 1}
              onClick={() => setLayout(moveColumn(layout, c, i + 1))}
            >
              ↓
            </button>
            <input
              aria-label={`Width of ${col.name}`}
              type="range"
              min={minWidth}
              max={maxWidth}
              value={widths[c] ?? 180}
              onChange={(e) => resize(c, e.target.valueAsNumber)}
            />
          </div>
        );
      })}
      <button className="result-link" onClick={reset}>
        Restore columns
      </button>
    </>
  );
}

export function updateDraft(result: Result, table: string, row: number, field: number, value: string | null) {
  const original = result.rows[row],
    { columns } = result;
  const type = columns[field].type;
  if (
    !columns.every((c, i) => canRepresent(c.type, original[i])) ||
    !canRepresent(type, value) ||
    (value != null && numeric(type) && !/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value))
  )
    return null;
  const match = columns.map((_, i) => predicate(equality(i, original[i]), columns)).join("\n  AND ");
  // The SQL is only a draft. Guard against identical rows, including ones outside the returned page.
  return `UPDATE ${table}\nSET ${identifier(columns[field].name)} = ${literal(value, type)}\nWHERE ${match}\n  AND (SELECT count(*) FROM ${table} WHERE ${match}) = 1;`;
}

export function EditDraft({
  result,
  table,
  row,
  field,
  onOpen,
  close,
}: {
  result: Result;
  table: string;
  row: number;
  field: number;
  onOpen: (sql: string) => void;
  close: () => void;
}) {
  const [column, setColumn] = useState(field);
  const old = result.rows[row][column];
  const [input, setInput] = useState(String(old ?? ""));
  const [nil, setNil] = useState(old == null);
  const sql = updateDraft(result, table, row, column, nil ? null : input);
  const dirty = nil ? old != null : old == null || input !== String(old);
  return (
    <Dialog title="Review source edit" close={close}>
      <strong>
        {result.environment} · {table}
      </strong>
      <div className="result-tools">
        <select
          aria-label="Column to edit"
          value={column}
          onChange={(e) => {
            const c = Number(e.target.value),
              v = result.rows[row][c];
            setColumn(c);
            setInput(String(v ?? ""));
            setNil(v == null);
          }}
        >
          {result.columns.map((c, i) => (
            <option key={i} value={i}>
              {c.name} · {c.type}
            </option>
          ))}
        </select>
        <label className="result-check">
          <input type="checkbox" checked={nil} onChange={(e) => setNil(e.target.checked)} />
          Set NULL
        </label>
      </div>
      <textarea aria-label="New value" disabled={nil} value={input} onChange={(e) => setInput(e.target.value)} />
      <div className="result-tools">
        <del>{display(old)}</del> → <strong>{display(nil ? null : input)}</strong>
      </div>
      <p className="hint">
        Review before running. The draft checks for exactly one match across all original values. It cannot verify the
        source snapshot or prevent concurrent changes.
      </p>
      {sql ? (
        <details open>
          <summary>UPDATE draft</summary>
          <pre className="view-sql-box">{sql}</pre>
        </details>
      ) : (
        <p className="hint">
          Check the value. Drafts require exact decimals and cannot use shortened values or complex types. Try a fresh preview.
        </p>
      )}
      <button className="button small primary" disabled={!dirty || !sql} onClick={() => sql && onOpen(sql)}>
        Open draft in new worksheet
      </button>
    </Dialog>
  );
}

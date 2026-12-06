import { autocompletion } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { PostgreSQL, sql as sqlLang } from "@codemirror/lang-sql";
import { HighlightStyle, bracketMatching, foldGutter, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { highlightSelectionMatches, searchKeymap } from "@codemirror/search";
import { Compartment, EditorState } from "@codemirror/state";
import { EditorView, drawSelection, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, placeholder } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { useEffect, useRef } from "react";
import type { CatalogDatabase } from "../api";

// Syntax highlighting mapped directly to Iceberg Data Platform Design System tokens (works in light & dark).
const designSystemHighlight = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword], color: "var(--action-text)", fontWeight: "600" },
  { tag: [tags.string, tags.special(tags.string)], color: "var(--series-4)" },
  { tag: [tags.number, tags.bool, tags.null], color: "var(--series-2)" },
  { tag: [tags.comment, tags.lineComment, tags.blockComment], color: "var(--text-secondary)", fontStyle: "italic" },
  { tag: [tags.typeName, tags.className, tags.standard(tags.name)], color: "var(--series-5)" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName)], color: "var(--series-1)" },
  { tag: [tags.operator, tags.punctuation], color: "var(--text-secondary)" },
]);

const editorTheme = EditorView.theme({
  "&": {
    height: "100%",
    backgroundColor: "var(--surface)",
    color: "var(--text-primary)",
    fontFamily: "var(--mono)",
    fontSize: "0.875rem",
  },
  ".cm-scroller": {
    overflow: "auto",
    lineHeight: "1.6",
    fontFamily: "var(--mono)",
  },
  ".cm-content": {
    padding: "12px 0",
    caretColor: "var(--text-display)",
  },
  ".cm-cursor, .cm-dropCursor": {
    borderLeftColor: "var(--text-display)",
    borderLeftWidth: "2px",
  },
  ".cm-gutters": {
    backgroundColor: "var(--surface)",
    color: "var(--text-disabled)",
    borderRight: "1px solid var(--border)",
    paddingRight: "6px",
  },
  ".cm-activeLine": {
    backgroundColor: "color-mix(in srgb, var(--surface-raised) 65%, transparent)",
  },
  ".cm-activeLineGutter": {
    backgroundColor: "var(--surface-raised)",
    color: "var(--text-primary)",
  },
  "&.cm-focused .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection": {
    backgroundColor: "var(--action-quiet)",
  },
  ".cm-tooltip": {
    backgroundColor: "var(--surface-raised)",
    border: "1px solid var(--border-visible)",
    borderRadius: "var(--radius-field)",
    color: "var(--text-primary)",
  },
  ".cm-tooltip-autocomplete ul li[aria-selected]": {
    backgroundColor: "var(--action-quiet)",
    color: "var(--action-quiet-text)",
  },
  ".cm-placeholder": {
    color: "var(--text-disabled)",
  },
});

function buildSchema(databases: CatalogDatabase[], columnCache: Record<string, string[]>) {
  const schema: Record<string, Record<string, Record<string, string[]>>> = {};
  for (const db of databases) {
    const nsMap: Record<string, Record<string, string[]>> = {};
    for (const ns of db.namespaces) {
      const objMap: Record<string, string[]> = {};
      for (const tbl of ns.tables) {
        const key = `${db.name}.${ns.label}.${tbl}`;
        objMap[tbl] = columnCache[key] ?? [];
      }
      for (const vw of ns.views) {
        const key = `${db.name}.${ns.label}.${vw}`;
        objMap[vw] = columnCache[key] ?? [];
      }
      nsMap[ns.label] = objMap;
    }
    schema[db.name] = nsMap;
  }
  return schema;
}

export type SqlEditorHandle = {
  insertAtCursor: (text: string) => void;
  getSelectionOrAll: () => string;
};

export function SqlEditor({
  value,
  onChange,
  onRun,
  databases,
  defaultDatabase,
  columnCache,
  editorRef,
}: {
  value: string;
  onChange: (next: string) => void;
  onRun: (sqlToRun: string) => void;
  databases: CatalogDatabase[];
  defaultDatabase: string | null;
  columnCache: Record<string, string[]>;
  editorRef?: React.MutableRefObject<SqlEditorHandle | null>;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<EditorView | null>(null);
  const sqlCompartment = useRef(new Compartment());
  const onChangeRef = useRef(onChange);
  const onRunRef = useRef(onRun);
  onChangeRef.current = onChange;
  onRunRef.current = onRun;

  useEffect(() => {
    if (!hostRef.current) return;
    const runShortcut = keymap.of([
      {
        key: "Mod-Enter",
        run: (view) => {
          const sel = view.state.selection.main;
          const text = sel.empty ? view.state.doc.toString() : view.state.sliceDoc(sel.from, sel.to);
          onRunRef.current(text);
          return true;
        },
      },
    ]);

    const state = EditorState.create({
      doc: value,
      extensions: [
        runShortcut,
        lineNumbers(),
        highlightActiveLineGutter(),
        foldGutter(),
        drawSelection(),
        indentOnInput(),
        bracketMatching(),
        highlightActiveLine(),
        highlightSelectionMatches(),
        history(),
        autocompletion(),
        placeholder("Write DuckDB SQL… Press Ctrl/Cmd+Enter to run"),
        syntaxHighlighting(designSystemHighlight),
        editorTheme,
        sqlCompartment.current.of(
          sqlLang({
            dialect: PostgreSQL,
            upperCaseKeywords: true,
            schema: buildSchema(databases, columnCache),
            defaultSchema: defaultDatabase ?? undefined,
          }),
        ),
        keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap, indentWithTab]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) {
            onChangeRef.current(update.state.doc.toString());
          }
        }),
      ],
    });

    const view = new EditorView({ state, parent: hostRef.current });
    viewRef.current = view;

    if (editorRef) {
      editorRef.current = {
        insertAtCursor: (text: string) => {
          const v = viewRef.current;
          if (!v) return;
          const { from, to } = v.state.selection.main;
          v.dispatch({
            changes: { from, to, insert: text },
            selection: { anchor: from + text.length },
          });
          v.focus();
        },
        getSelectionOrAll: () => {
          const v = viewRef.current;
          if (!v) return "";
          const sel = v.state.selection.main;
          return sel.empty ? v.state.doc.toString() : v.state.sliceDoc(sel.from, sel.to);
        },
      };
    }

    return () => {
      view.destroy();
      viewRef.current = null;
      if (editorRef) editorRef.current = null;
    };
    // Mount once; value and schema updates sync via dedicated effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sync external document updates (tab switch, format, load saved query)
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (current !== value) {
      view.dispatch({ changes: { from: 0, to: current.length, insert: value } });
    }
  }, [value]);

  // Reconfigure SQL schema completion dynamically when catalog metadata or columns update
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    view.dispatch({
      effects: sqlCompartment.current.reconfigure(
        sqlLang({
          dialect: PostgreSQL,
          upperCaseKeywords: true,
          schema: buildSchema(databases, columnCache),
          defaultSchema: defaultDatabase ?? undefined,
        }),
      ),
    });
  }, [databases, defaultDatabase, columnCache]);

  return <div className="sql-editor-host" ref={hostRef} aria-label="SQL Editor" />;
}

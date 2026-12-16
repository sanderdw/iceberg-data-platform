import { StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import "./styles.css";
import "./results.css";
import "./builder.css";
import { App, type SqlWorkbenchProps } from "./App";

declare global {
  interface Window {
    IcebergSql?: {
      mount: (container: HTMLElement, props: SqlWorkbenchProps) => void;
      update: (props: SqlWorkbenchProps) => void;
      openQuery: (sql: string, database?: string | null, title?: string) => void;
      unmount: () => void;
    };
  }
}

let root: Root | null = null;
let currentProps: SqlWorkbenchProps | null = null;
let pendingCounter = 0;

function render(props: SqlWorkbenchProps) {
  currentProps = props;
  if (!root) return;
  root.render(
    <StrictMode>
      <App key={JSON.stringify([props.userId, props.team, props.environment])} {...props} />
    </StrictMode>,
  );
}

window.IcebergSql = {
  mount(container, props) {
    if (!root) {
      root = createRoot(container);
    }
    render(props);
  },
  update(props) {
    const sameScope =
      currentProps &&
      props.userId === currentProps.userId &&
      props.team === currentProps.team &&
      props.environment === currentProps.environment;
    render({ ...props, pendingQuery: sameScope ? currentProps?.pendingQuery : undefined });
  },
  openQuery(sql, database = null, title = "Query") {
    if (!currentProps) return;
    pendingCounter += 1;
    render({
      ...currentProps,
      pendingQuery: { id: pendingCounter, sql, database, title },
    });
  },
  unmount() {
    root?.unmount();
    root = null;
    currentProps = null;
  },
};

window.dispatchEvent(new CustomEvent("iceberg-sql-ready"));

import type { ReactNode } from "react";
import { Icon } from "./Icon";

// An alert from the design system: info (a sky blue tint) or an error (a red tint), with an optional title; never a
// coloured bar or border.
export function Notice({ error, title, children }: { error?: boolean; title?: string; children: ReactNode }) {
  return (
    <div className={`alert${error ? " error" : ""}`} role={error ? "alert" : undefined}>
      <Icon kind={error ? "alert" : "info"} />
      <div>
        {title && <strong className="alert-title">{title}</strong>}
        <p>{children}</p>
      </div>
    </div>
  );
}

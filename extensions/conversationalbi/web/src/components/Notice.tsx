import type { ReactNode } from "react";
import { Icon } from "./Icon";

// A note (.notice, grey) or an error (.notice.error, a red tint with a red icon); never a coloured bar or border.
export function Notice({ error, title, children }: { error?: boolean; title?: string; children: ReactNode }) {
  return (
    <div className={`notice${error ? " error" : ""}`} role={error ? "alert" : undefined}>
      <Icon kind={error ? "alert" : "info"} />
      <div className="notice-body">
        {title && <strong>{title}</strong>}
        <p>{children}</p>
      </div>
    </div>
  );
}

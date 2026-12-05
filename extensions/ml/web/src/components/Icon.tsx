import type { ReactNode } from "react";

// Line icons on a 24px grid with a 1.5 stroke, as in the platform portals.
const PATHS = {
  alert: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5v5.5M12 16.5v.01" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5.5M12 7.5v.01" />
    </>
  ),
};

export function Icon({ kind }: { kind: keyof typeof PATHS }) {
  return <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">{PATHS[kind]}</svg>;
}

// A note (grey, with an icon) or an error (a red tint, with a red icon): never a coloured bar or border. An error is
// an alert, so a screen reader reads it when it appears.
export function Notice({ error = false, children }: { error?: boolean; children: ReactNode }) {
  return (
    <p className={error ? "notice error" : "notice"} role={error ? "alert" : undefined}>
      <Icon kind={error ? "alert" : "info"} />
      <span>{children}</span>
    </p>
  );
}

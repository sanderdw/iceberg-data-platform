import type { ReactNode } from "react";

// Line icons on a 24px grid with a 1.5 stroke, as in the platform portals.
const PATHS = {
  builder: <path d="M4 3h6v6H4z M14 15h6v6h-6z M7 9v9h7 M14 6h6 M17 3v6" />,
  table: <path d="M3 4h18v16H3z M3 9h18 M10 9v11 M3 14.5h18" />,
  sum: <path d="M18 7V4H6l7 8-7 8h12v-3" />,
  group: <path d="M4 4h16v5H4z M4 14h7v6H4z M15 14h5v6h-5z" />,
  order: <path d="M4 5h11 M4 10h8 M4 15h5 M18 8v12m-4-4 4 4 4-4" />,
  eye: <path d="M2 12Q12 -3 22 12Q12 27 2 12Z M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0" />,
  join: <path d="M15 12a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0 M22 12a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0" />,
  fx: <path d="M4 19h2c3 0 2-14 6-14h2 M5 10h8 M14 12l6 7 M20 12l-6 7" />,
  down: <path d="m6 9 6 6 6-6" />,
  undo: <path d="M9 5 4 10l5 5 M4 10h10a5 5 0 0 1 0 10" />,
  redo: <path d="m15 5 5 5-5 5 M20 10H10a5 5 0 0 0 0 10" />,
  profile: <path d="M3 20V10h4v10zM10 20V4h4v16zM17 20v-7h4v7z" />,
  columns: <path d="M3 4h18v16H3zM9 4v16M15 4v16" />,
  filter: <path d="M3 4h18l-7 8v7l-4 2v-9z" />,
  pin: <path d="M7 4h10M8 4l1 7-4 4h14l-4-4 1-7M12 15v6" />,
  arrow: <path d="M4 12h16m-6-6 6 6-6 6" />,
  expand: <path d="M9 4H4v5M15 4h5v5M4 15v5h5M15 20h5v-5" />,
  shrink: <path d="M4 9h5V4m6 0v5h5M4 15h5v5m6 0v-5h5" />,
  storage: <path d="m2 7 10-5 10 5-10 5z M2 12l10 5 10-5M2 17l10 5 10-5" />,
  duplicates: <path d="M3 4h13v6H3z M3 14h13v6H3z M19 7h2v10h-2" />,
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
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      {PATHS[kind]}
    </svg>
  );
}

// An alert from the design system: info (a sky blue tint) or an error (a red tint), each with its icon; never a
// coloured bar or border. An error has role alert, so a screen reader reads it when it appears.
export function Notice({ error = false, children }: { error?: boolean; children: ReactNode }) {
  return (
    <p className={error ? "alert error" : "alert"} role={error ? "alert" : undefined}>
      <Icon kind={error ? "alert" : "info"} />
      <span>{children}</span>
    </p>
  );
}

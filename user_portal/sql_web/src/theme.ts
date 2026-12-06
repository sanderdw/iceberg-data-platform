import { useEffect, useState } from "react";

export type Theme = "dark" | "light";
const KEY = "iceberg-theme";

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function applyTheme(theme: Theme) {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.classList.toggle("dark", theme === "dark");
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#f5f5f5" : "#000000");
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    /* keep for this page only */
  }
  window.dispatchEvent(new Event("sql-theme"));
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    const update = () => setTheme(currentTheme());
    window.addEventListener("sql-theme", update);
    return () => window.removeEventListener("sql-theme", update);
  }, []);
  return [theme, () => applyTheme(theme === "dark" ? "light" : "dark")];
}

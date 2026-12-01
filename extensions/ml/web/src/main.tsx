import "@copilotkit/react-core/v2/styles.css";
import "./styles.css";
import "./apps-menu.css";
import "./settings.css";
import "./account-menu.css";
import "./ml.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { applyTheme, initialTheme } from "./theme";

applyTheme(initialTheme(), false);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

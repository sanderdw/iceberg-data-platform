// The Iceberg Data Platform Design System first, unchanged from contracts/design-system/v1; then CopilotKit's chat, the
// header menus and Settings (contracts/bridge/v1), and last what is specific to this app.
import "./design-system.css";
import "@copilotkit/react-core/v2/styles.css";
import "./apps-menu.css";
import "./account-menu.css";
import "./settings.css";
import "./styles.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

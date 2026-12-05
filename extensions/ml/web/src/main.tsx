// The Iceberg Data Platform Design System first (contracts/design-system/v1, copied unchanged), then CopilotKit's
// chat, the header menus and Settings of the bridge contract, and only then this app's own styles.
import "./design-system.css";
import "@copilotkit/react-core/v2/styles.css";
import "./apps-menu.css";
import "./settings.css";
import "./account-menu.css";
import "./styles.css";
import "./ml.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

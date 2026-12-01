// The CopilotKit runtime between the chat UI and the agent. It runs on an internal network only:
// the gateway proxies the browser's chat requests here, and this forwards them to the agent's AG-UI
// endpoint. It holds no platform credentials, keeps conversations in memory and sends no telemetry.
import http from "node:http";
import { HttpAgent } from "@ag-ui/client";
import { CopilotRuntime, InMemoryAgentRunner } from "@copilotkit/runtime/v2";
import { createCopilotNodeListener } from "@copilotkit/runtime/v2/node";

const key = process.env.RUNTIME_KEY;
if (!key || key.length < 32) {
  console.error("RUNTIME_KEY is missing: run `uv run python -m scripts.setup` in extensions/ml.");
  process.exit(1);
}

const runtime = new CopilotRuntime({
  agents: {
    teacher: new HttpAgent({
      url: process.env.AGENT_URL ?? "http://ml-gateway:3020/",
      headers: { "X-ML-Runtime-Key": key },
    }),
  },
  runner: new InMemoryAgentRunner(),
  // Open Generative UI: lets the teacher stream sandboxed Chart.js result visualizations into the chat.
  openGenerativeUI: { agents: ["teacher"] },
  // Only the gateway's run ticket travels to the agent: no cookies, no other inbound headers.
  forwardHeaders: { allow: ["x-ml-run-ticket"] },
});

const listener = createCopilotNodeListener({ runtime, basePath: "/api/copilotkit", activateChannels: false });

http
  .createServer((request, response) => {
    if (request.url === "/health") {
      response.writeHead(200, { "content-type": "application/json" }).end('{"status":"ok"}');
      return;
    }
    listener(request, response);
  })
  .listen(Number(process.env.PORT ?? 4000), "0.0.0.0", () => console.log("CopilotKit runtime listening"));

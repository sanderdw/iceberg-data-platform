# AI agents

Both portals and every extension serve a [Model Context Protocol](https://modelcontextprotocol.io) server at `/mcp`, so an AI agent works with your data with your own permissions. The agent signs in through Keycloak with your own account. This page shows how to connect each agent, on `localhost` and on an `https` address.

## MCP servers

Each server has its own address and its own Keycloak client. The client ID is the server's name, as the examples on this page register it, followed by `-mcp`: `iceberg-user` signs in through `iceberg-user-mcp`, `iceberg-dbt` through `iceberg-dbt-mcp`. The path is always `/mcp`.

| Server | Keycloak client | On localhost | Over https, for example | For |
| --- | --- | --- | --- | --- |
| User portal | `iceberg-user-mcp` | `http://localhost:3002/mcp` | `https://users.<domain>/mcp` | Databases, catalog, SQL workbench, semantic models and data shares, as you. See [core MCP tools](mcp.md) |
| Administration portal | `iceberg-admin-mcp` | `http://localhost:3000/mcp` | `https://admin.<domain>/mcp` | Teams, users and databases, with the `platform-admin` role. See the [administration guide](admin-guide.md#connect-an-mcp-client) |
| Notebooks (marimo) | `iceberg-notebooks-mcp` | `http://localhost:3016/mcp` | `https://notebooks.<domain>/mcp` | Launching and managing interactive Python notebooks as you. See [Notebooks](notebooks.md#api-and-mcp-server) |
| Conversational BI | `iceberg-conversationalbi-mcp` | `http://localhost:3007/mcp` | `https://cbi.<domain>/mcp` | Governed questions over semantic models. See [Conversational BI](conversational-bi.md#mcp-tools) |
| dbt pipelines | `iceberg-dbt-mcp` | `http://localhost:3004/mcp` | `https://dbt.<domain>/mcp` | Building, testing and scheduling pipelines. See [dbt pipelines](dbt.md#mcp-tools) |
| Ingestion (dlt) | `iceberg-ingestion-mcp` | `http://localhost:3008/mcp` | `https://ingest.<domain>/mcp` | Loading APIs, files and one-time database copies. See [Ingestion (dlt)](ingestion.md#mcp-tools) |
| Replication (OLake, beta) | `iceberg-replication-mcp` | `http://localhost:3014/mcp` | `https://replicate.<domain>/mcp` | Keeping operational databases in step. See [Replication (OLake)](replication.md#mcp-tools) |
| Maintenance (beta) | `iceberg-maintenance-mcp` | `http://localhost:3013/mcp` | `https://maintain.<domain>/mcp` | Table health, maintenance policies and runs. See [Maintenance](maintenance.md#connect-an-ai-agent) |
| Evaluations | `iceberg-evaluations-mcp` | `http://localhost:3012/mcp` | `https://eval.<domain>/mcp` | Checking Conversational BI's answers against known answers. See [Evaluations](evaluations.md#connect-an-ai-agent) |
| Machine Learning | `iceberg-ml-mcp` | `http://localhost:3015/mcp` | `https://ml.<domain>/mcp` | Profiling a table, training and explaining a model, scoring a table. See [Machine Learning](machine-learning.md#connect-an-ai-agent) |

The extension servers exist only when that [extension](extensions.md) is installed.

### On localhost

A Compose installation without a reverse proxy serves every server on its own port of `localhost`. The port is part of the address: `3002` is the user portal, `3000` the administration portal, and each extension has its own, as in the table. If you changed a port, such as `USER_PORT` or `PORT` in `.env`, use that one. The agent must run on the same computer as the platform.

This port has nothing to do with the agent's sign-in callback. An agent on your computer listens on a port of its own choosing while you sign in, and Keycloak accepts any `localhost` or `127.0.0.1` port for it.

### Over https

On [Kubernetes](install-kubernetes.md#addresses-and-sign-in), or with Compose behind a [reverse proxy](configuration.md#compose), every server has its own host name on port 443 instead of its own port. The host names are the ones your administrator chose: `PORTAL_ORIGIN`, `USER_ORIGIN` and each extension's `EXTENSION_ORIGIN` with Compose, the chart's hosts on Kubernetes. The table shows the chart's usual names. Add `/mcp` to the address you open in the browser.

An `https` address is needed for agents that connect from their vendor's servers, such as [Claude on the web](#claude-on-the-web-desktop-and-mobile).

## What every agent needs

- **The address** of the server, over streamable HTTP.
- **The server's Keycloak client ID** from the table, without a client secret. The platform has no dynamic client registration, so an agent that tries to register itself is refused (see [troubleshooting](#troubleshooting)).
- **The scopes** `openid`, `profile` and `offline_access`, if the agent asks. `offline_access` gives a refresh token, so you sign in again less often.
- **A callback Keycloak accepts.** Agents on your computer use `localhost` and need nothing more. Agents whose sign-in returns through their vendor's website, such as Claude on the web and Google Antigravity, need their callback in `MCP_REDIRECT_URIS` (see [callbacks of hosted agents](#callbacks-of-hosted-agents)).

| Agent | Register the server | Callback | Sign in |
| --- | --- | --- | --- |
| [Claude Code](#claude-code) | `claude mcp add` | `localhost` | On the first tool call, or `/mcp` › Authenticate |
| [Codex](#codex) (CLI and IDE extension) | `~/.codex/config.toml` | `localhost` | `codex mcp login <name>` |
| [GitHub Copilot in VS Code](#github-copilot-in-vs-code) | `.vscode/mcp.json` | `localhost` | Start the server from `mcp.json` |
| [GitHub Copilot CLI](#github-copilot-cli) | `~/.copilot/mcp-config.json` | `localhost` | On first use |
| [OpenCode](#opencode) | `opencode.json` | `localhost` | `opencode mcp auth <name>` |
| [Google Antigravity](#google-antigravity) | `~/.gemini/config/mcp_config.json` | `https://antigravity.google/oauth-callback`, in `MCP_REDIRECT_URIS` | **Customizations › Installed › MCP Servers › Authenticate** |
| [Claude on the web, desktop and mobile](#claude-on-the-web-desktop-and-mobile) | **Settings › Connectors** | `https://claude.ai/api/mcp/auth_callback`, in `MCP_REDIRECT_URIS` | **Connect** |

The examples below register the user portal as `iceberg-user`. For another server, change the name, the address and the client ID.

## Claude Code

=== "On localhost"

    ```bash
    claude mcp add --transport http --client-id iceberg-user-mcp iceberg-user http://localhost:3002/mcp
    ```

=== "Over https"

    ```bash
    claude mcp add --transport http --client-id iceberg-user-mcp iceberg-user https://users.<domain>/mcp
    ```

Claude Code opens Keycloak in your browser on the first tool call. To sign in earlier or again, run `/mcp` and choose **Authenticate**. Leave out `--client-id` and Claude Code tries to register itself, which the platform refuses.

## Codex

In `~/.codex/config.toml`, then run `codex mcp login iceberg-user`:

=== "On localhost"

    ```toml
    [mcp_servers.iceberg-user]
    url = "http://localhost:3002/mcp"
    scopes = ["openid", "profile", "offline_access"]

    [mcp_servers.iceberg-user.oauth]
    client_id = "iceberg-user-mcp"
    ```

=== "Over https"

    ```toml
    [mcp_servers.iceberg-user]
    url = "https://users.<domain>/mcp"
    scopes = ["openid", "profile", "offline_access"]

    [mcp_servers.iceberg-user.oauth]
    client_id = "iceberg-user-mcp"
    ```

Keep the `scopes` line. Without it, Codex asks Keycloak for every scope it advertises, and the sign-in fails with `invalid_scope` ([openai/codex#35253](https://github.com/openai/codex/issues/35253)).

## GitHub Copilot in VS Code

In `.vscode/mcp.json`, then start the server from that file:

=== "On localhost"

    ```json
    {"servers": {"iceberg-user": {"type": "http", "url": "http://localhost:3002/mcp", "oauth": {"clientId": "iceberg-user-mcp"}}}}
    ```

=== "Over https"

    ```json
    {"servers": {"iceberg-user": {"type": "http", "url": "https://users.<domain>/mcp", "oauth": {"clientId": "iceberg-user-mcp"}}}}
    ```

If GitHub Copilot reports that the server is "blocked by policy", your organization has turned off third-party MCP servers for Copilot. A GitHub organization owner must allow them.

## GitHub Copilot CLI

In `~/.copilot/mcp-config.json`, under `mcpServers`. If Copilot asks for a client ID when you first use the server, enter `iceberg-user-mcp`.

=== "On localhost"

    ```json
    "iceberg-user": {"type": "http", "url": "http://localhost:3002/mcp", "tools": ["*"], "oauthClientId": "iceberg-user-mcp", "oauthPublicClient": true}
    ```

=== "Over https"

    ```json
    "iceberg-user": {"type": "http", "url": "https://users.<domain>/mcp", "tools": ["*"], "oauthClientId": "iceberg-user-mcp", "oauthPublicClient": true}
    ```

## OpenCode

In `opencode.json`, then run `opencode mcp auth iceberg-user`. The `redirect_uri` is any free port on `127.0.0.1`.

=== "On localhost"

    ```json
    {
      "$schema": "https://opencode.ai/config.json",
      "mcp": {
        "servers": {
          "iceberg-user": {
            "type": "remote",
            "url": "http://localhost:3002/mcp",
            "oauth": {
              "client_id": "iceberg-user-mcp",
              "scope": "openid profile offline_access",
              "redirect_uri": "http://127.0.0.1:19876/callback"
            }
          }
        }
      }
    }
    ```

=== "Over https"

    ```json
    {
      "$schema": "https://opencode.ai/config.json",
      "mcp": {
        "servers": {
          "iceberg-user": {
            "type": "remote",
            "url": "https://users.<domain>/mcp",
            "oauth": {
              "client_id": "iceberg-user-mcp",
              "scope": "openid profile offline_access",
              "redirect_uri": "http://127.0.0.1:19876/callback"
            }
          }
        }
      }
    }
    ```

## Google Antigravity

Antigravity's sign-in returns through `https://antigravity.google/oauth-callback`, also when the agent runs on your computer. Your administrator adds that callback to [`MCP_REDIRECT_URIS`](#callbacks-of-hosted-agents) once. Then register the server in `~/.gemini/config/mcp_config.json`, or `.agents/mcp_config.json` in a project:

=== "On localhost"

    ```json
    {"mcpServers": {"iceberg-user": {"serverUrl": "http://localhost:3002/mcp", "oauth": {"clientId": "iceberg-user-mcp"}}}}
    ```

=== "Over https"

    ```json
    {"mcpServers": {"iceberg-user": {"serverUrl": "https://users.<domain>/mcp", "oauth": {"clientId": "iceberg-user-mcp"}}}}
    ```

In Antigravity, open **Customizations › Installed › MCP Servers** and choose **Authenticate** next to the server. Sign in in the browser, copy the authorization code Antigravity shows, paste it under **Enter authorization code** and choose **Submit**. Without the `oauth` block, Antigravity tries to register itself, which the platform refuses.

## Claude on the web, desktop and mobile

Claude on claude.ai and in the Claude apps connects from Anthropic's servers, not from your computer. The server needs an `https` address that is reachable from the internet, and your administrator adds Claude's callback to [`MCP_REDIRECT_URIS`](#callbacks-of-hosted-agents) once.

In Claude, open **Settings › Connectors › Add custom connector** and enter the server's address, such as `https://users.<domain>/mcp`. Under **OAuth client**, choose **Use your own OAuth client**, enter the server's Keycloak client from the table, such as `iceberg-user-mcp` or `iceberg-ingestion-mcp`, and leave the secret empty. Don't choose **Register automatically**: the platform has no dynamic client registration. Then choose **Connect** and sign in with your own account.

## Other agents

Any other MCP client works if it supports streamable HTTP and OAuth with a public client ID. Give it the address, the client ID from the table and no secret. If it signs in through `localhost`, it needs nothing more. If it signs in through its vendor's website, find the callback URL in its documentation and add it to `MCP_REDIRECT_URIS`.

## Callbacks of hosted agents

Keycloak accepts any `localhost` and `127.0.0.1` callback, and on other hosts only the exact `https` callbacks in `MCP_REDIRECT_URIS`. Add the agents you use to `.env`, comma-separated:

```bash
MCP_REDIRECT_URIS=https://claude.ai/api/mcp/auth_callback,https://antigravity.google/oauth-callback
```

| Agent | Callback |
| --- | --- |
| Claude on the web, desktop and mobile | `https://claude.ai/api/mcp/auth_callback` |
| Google Antigravity | `https://antigravity.google/oauth-callback` |

Apply it with `docker compose run --build --rm keycloak-bootstrap`. On Kubernetes, set the chart's `mcpRedirectUris` and run `helm upgrade`. Every MCP server's Keycloak client then accepts these callbacks. Each person still signs in with their own account.

## Troubleshooting

**"Dynamic Client Registration rejected", "Trusted Hosts" or `insufficient_scope` from `clients-registrations`.** The agent tried to register itself because it has no client ID. Add the server's client ID from the table, as in the examples above.

**"Invalid parameter: redirect_uri" in Keycloak.** The agent signs in through a callback that is neither on `localhost` nor in `MCP_REDIRECT_URIS`. Ask your administrator to add it.

**`invalid_scope`.** The agent asked for a scope the client doesn't have. Limit it to `openid`, `profile` and `offline_access`, as for [Codex](#codex).

**"Failed to connect" with `ENOTFOUND` or `ECONNREFUSED`.** The address doesn't exist or doesn't answer, for example an ended quick-share tunnel, or a `localhost` port on another computer. Register the server again with the current address.

## What the agent can do

Every team member can browse the catalog, preview rows and answer questions from semantic models. Writers also publish and delete semantic models; team administrators also create, rename and delete databases and manage data shares. Destructive tools require the exact name. An external share's client secret is returned once, so the agent sees it; hand it only to the recipient.

[Core MCP tools](mcp.md) describes every user portal tool and [MCP design](mcp-design.md) why the tools work the way they do. Each extension's page describes its own tools. The [agent skills](agent-skills.md) in the installation folder teach an agent common tasks, such as building a semantic model or setting up a class.

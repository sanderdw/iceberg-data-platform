---
name: demo-company
description: Set up a fictional demo company for a class or training on an Iceberg Data Platform installation through the administration MCP server. It asks how many participants there are and creates an Energy, Webshop or Retail company with one account per participant, spread over teams with their own databases. It ends with a sign-in summary of every username and one-time password. Use when the user wants demo data, a training or workshop environment, a sample tenant, test users or a quick way to explore the platform.
metadata:
  audience: operator
---

# Demo company for Iceberg Data Platform

This skill fills an installation with a believable fictional company, sized for a class or training:
- one account per participant (1 to 48)
- up to 6 teams of about 4 people, each person in exactly one team
- 2 databases per team (one production, one development)
- in each team: one team admin, everyone else a writer (no read-only accounts, so every participant can create tables and run notebooks)
- the platform administrator: read-only access to every team, so the trainer can follow all databases in the user portal

Everything goes through the administration portal's MCP server, the same API the portal uses, so the result behaves exactly like data an administrator entered by hand.

## Rules

- **One account per participant.** Create exactly as many demo accounts as the class has participants. The trainer uses the platform administrator account and does not count as a participant.
- **One team per person.** Every `create_user` call gets exactly one membership. Never add a demo user to a second team, and never call `update_user_access` to add teams to a demo user.
- **Roles are `admin` or `writer` only.** Never `reader`, because trainees must be able to work hands-on. Never `bucket-admin`.
- **The platform administrator reads everything.** Their own platform user is the only exception to the rules above: it gets `reader` in every blueprint team (step 5) and never counts as a participant.
- Only create teams and databases from the chosen blueprint, and people from the people pool. Never rename, move or delete existing teams, databases or users unless the user explicitly asks for cleanup.
- These accounts are fictional demo accounts, and the user asked for their passwords. Collecting each `identity.temporaryPassword` into the summary below is the purpose of this skill. Show the passwords in that summary and in the credentials file; do not copy them anywhere else.

## On a Kubernetes installation

This skill reads a few values from `.env`, which a Kubernetes installation does not have. Use these instead, and ask the user for the domain:
- `PORTAL_ORIGIN` is `https://admin.<domain>` and `USER_ORIGIN` is `https://users.<domain>`.
- The platform administrator is `platform-admin`; the user reads its one-time password themselves with `kubectl -n <namespace> get secret iceberg-platform -o jsonpath='{.data.PLATFORM_ADMIN_PASSWORD}' | base64 -d`.
- Write the credentials file and the slips to the current folder, instead of the installation directory.

## 1. Check the MCP connection

You need the tools of the administration MCP server: `get_overview`, `create_team`, `create_database`, `create_user`, `find_accounts`, `link_user`, `list_users`, `update_user_access` and `retry_user_setup`. Your agent may show them with a prefix, usually the server name (`iceberg-admin`). Call `get_overview` once. It must succeed and report the provider online.

If the tools are missing, stop and tell the user how to connect. Pick the recipe for the agent you are running in, and fill in the administration address. `<URL>` is `PORTAL_ORIGIN` from `.env` plus `/mcp`, by default `http://localhost:3000/mcp`; after the quick-share skill, the administration tunnel address.

1. Sign in once at the administration portal as the platform administrator from `.env` (`PLATFORM_ADMIN_USERNAME` / `PLATFORM_ADMIN_PASSWORD`) and set a new password.
2. Register the MCP server:

   | Agent | Register | Sign in |
   |---|---|---|
   | Codex (CLI and IDE extension) | In `~/.codex/config.toml`: `[mcp_servers.iceberg-admin]` with `url = "<URL>"` and `scopes = ["openid", "profile", "offline_access"]`, plus `[mcp_servers.iceberg-admin.oauth]` with `client_id = "iceberg-admin-mcp"` | `codex mcp login iceberg-admin` |
   | GitHub Copilot in VS Code | In `.vscode/mcp.json`: `{"servers": {"iceberg-admin": {"type": "http", "url": "<URL>", "oauth": {"clientId": "iceberg-admin-mcp"}}}}` | Start the server from `mcp.json`; VS Code opens the sign-in |
   | GitHub Copilot CLI | In `~/.copilot/mcp-config.json` under `mcpServers`: `"iceberg-admin": {"type": "http", "url": "<URL>", "tools": ["*"], "oauthClientId": "iceberg-admin-mcp", "oauthPublicClient": true}` | On first use; if asked for a client ID, enter `iceberg-admin-mcp` |
   | Claude Code | `claude mcp add --transport http --client-id iceberg-admin-mcp iceberg-admin <URL>` | On the first tool call |
   | Any other agent | A streamable HTTP MCP server at `<URL>` with OAuth: public client ID `iceberg-admin-mcp`, no client secret, no dynamic registration, scopes `openid profile offline_access` | Callback on `localhost` or `127.0.0.1`, any port |

3. Start a new agent session so the tools load, then sign in as the platform administrator when the browser opens.

Codex needs the `scopes` line: without it, Codex asks Keycloak for scopes the client doesn't have and the sign-in fails with `invalid_scope`. If GitHub Copilot reports that the server is "blocked by policy", the user's organization has turned off third-party MCP servers for Copilot; a GitHub organization owner must allow them.

If a tool answers "Platform administrator access is required", the signed-in account lacks the `platform-admin` role. Sign in with the platform administrator instead.

## 2. Ask for the class size and the domain

Ask the user both questions together. If your agent has a tool for asking questions (for example `ask_user`, `vscode/askQuestions` or `AskUserQuestion`), use it. Otherwise ask in chat and stop until the user replies. Never guess the class size or the domain.

**How many participants are in the class?** A whole number from 1 to 48. For a larger group, suggest splitting it over several installations.

**Which company should you create?**
- **Energy**: Voltara Energy, a grid operator and energy supplier ([references/energy.md](references/energy.md))
- **Webshop**: Kiosko Online, an online home and lifestyle shop ([references/webshop.md](references/webshop.md))
- **Retail**: Linden Market, a chain of neighbourhood grocery stores ([references/retail.md](references/retail.md))

Read the chosen reference file and [references/people.md](references/people.md). The YAML blocks hold:
- the company's 6 teams in order of use
- the pool of 48 people

Each person's email is `<username>@<email_domain>` of the chosen company.

## 3. Plan the company

With `N` participants:
1. **Teams:** use the first `T = ceil(N / 4)` teams of the blueprint (at most 6). Each of these teams gets both of its databases. Unused teams are not created.
2. **Seats:** give each participant a seat in turn. The seat goes to the team with the fewest members, counting people already in it; on a tie, the earlier team in the blueprint wins. Team sizes then differ by at most one.
3. **Role:** a seat is `admin` when its team has no admin yet, so every team can manage its databases and data shares. All other seats are `writer`. There are no readers.
4. **People:** fill the seats in order with people from the pool, in list order. Skip anyone whose username already exists as a platform user or Keycloak account.

Examples:
- N = 1: one team with an admin.
- N = 10: 3 teams of 4, 3 and 3 people.
- N = 30: 6 teams of 5 people, each with an admin and 4 writers.

Show the plan in one short table (team, members, roles) and continue without waiting for confirmation.

### Running it again

Before planning, compare with `get_overview` (teams, databases, users). Running the skill again with a bigger class must only add what is missing:
- **Team** with a blueprint name exists: reuse its id.
- **Database** with the same name, team and environment exists: skip it.
- **Members:** platform users other than the platform administrator's own user who already belong to one of the blueprint's teams count as participants and as members of that team. Only create `N` minus that number of new accounts. They are listed in the summary as "existing, password unchanged". If they already number `N` or more, create nothing, and say so.
- **Usernames:** a pool username that exists as a platform user outside these teams is skipped. Before each `create_user`, call `find_accounts(username)` and skip the person if an account with that name exists. Never link an existing account.

## 4. Create

Work team by team through the `T` planned teams, in this order:
1. `create_team(name, description)`. Keep the returned team id (`team-…`).
2. `create_database(name, team=<team id>, environment, description)` for each database of the team.
3. `create_user(name=<username>, memberships=[{"team": <team id>, "role": <role>}], email, first_name, last_name)` for each planned seat of the team. Keep `identity.username` and `identity.temporaryPassword` from the result.
   - If it fails because the username already exists, give the seat to the next unused person in the pool.

If `create_user` reports an incomplete setup:
1. Find the user with `list_users`.
2. Call `retry_user_setup(user=<portal-… id>)` once. It may return the one-time password.
3. If the password is still missing, list the user as "setup incomplete: finish with Retry setup in Users" and continue.

Report any other error and continue with the next object. Never retry a failed create in a loop. At the end, the number of demo accounts in the blueprint's teams must equal `N`. If it doesn't, say how many are missing and why.

## 5. Give the platform administrator read access

Portal administration grants no data access, so give the administrator's own Keycloak account a platform user with `reader` in every blueprint team that exists now. The trainer then sees every demo database in the user portal (switch the active team to browse each one) and can read all tables, but can't change anything.

1. The account is `PLATFORM_ADMIN_USERNAME` from `.env` (default `platform-admin`). Call `find_accounts(<username>)`.
2. **Not linked yet:** `link_user(username=<username>, name=<username>, memberships=[{"team": <team id>, "role": "reader"}, …])` with one membership per blueprint team. Its password stays the same, so there is nothing to add to the summary.
3. **Already linked:** find its user in `list_users` (the user named `<username>`). Call `update_user_access(user=<portal-… id>, memberships=…)` with all of its current memberships plus `reader` in each blueprint team it isn't in yet. The call replaces the list, so a team you leave out is removed. Never lower a role it already holds in a team.
4. If the account can't be found or its user isn't in `list_users`, report it and continue.

This also runs when the skill runs again for a bigger class, so new teams are added.

## 6. Summary

Print the summary in your reply, then write the same content to `demo-company-<domain>-credentials.md` in the installation directory (the folder with `.env`). On macOS and Linux, run `chmod 600` on that file.

Use this format:

```markdown
# <Company> demo accounts: <N> participants

Administration portal: http://localhost:3000   (platform administrators only)
User portal:           http://localhost:3002   (everyone below)

Passwords are one-time: each person sets a new password at first sign-in.
This is the only copy; the platform does not store them.

## <team-name>: <team description>
Databases: <name> (production), <name> (development)

| # | Username | Name | Role | Temporary password |
|---|---|---|---|---|
| 1 | noor-bakker | Noor Bakker | admin | <password> |
| … | … | … | … | … |
```

- Use the actual portal addresses: `PORTAL_ORIGIN` and `USER_ORIGIN` from `.env`, such as the tunnel addresses after the quick-share skill.
- Number the rows across all teams from 1 to N, so the trainer can hand out one line per participant.
- Keep this format exactly: the slips script below reads it.
- End with counts: participants, teams, databases and users created or reused, whether the platform administrator has read access to every team, plus any problems.

Then make the printable sign-in slips, one per participant:
```sh
uv run .agents/skills/demo-company/scripts/slips.py demo-company-<domain>-credentials.md
```
It writes `demo-company-<domain>-slips.html` next to the credentials file, readable only by you on macOS and Linux. Each slip has the user portal address (from `USER_ORIGIN` in `.env`) with a QR code, the person's name, team, username and one-time password, and two steps: sign in and choose a password, then follow Getting started in the portal. The trainer opens it in a browser, prints it on A4 and cuts it into slips. If the platform is shared later with quick-share, that skill makes the slips again with the new address.

Tell the user both files hold live passwords and should be deleted once the accounts have been handed out.

## 7. Next steps to suggest

- The trainer signs in to the user portal with the platform administrator account to follow every team, read-only.
- Hand out the slips. Each participant signs in to the user portal and sees their own team's databases. Writers can create tables in the **SQL** workbench (and run Python notebooks if the Notebooks extension is installed); the team admin can also create databases and data shares. Getting started in the portal (`/#guide`) walks them through the browser, their own tools (DuckDB via `iceberg_connect.py`) and AI agents.
- For participants outside this machine's network, run the quick-share skill first or afterwards. Until then the addresses on the slips only work on this machine.
- The new databases are empty. Tables can be created directly in the **SQL** workbench, loaded via the example notebooks if the **Notebooks (marimo)** extension is installed, or written from participants' own tools via `iceberg_connect.py`. The admin MCP server cannot create tables.
- Data shares between teams are created by a team admin, in the user portal or through the user portal's MCP server.

## Cleanup (only when the user asks)

Deleting is irreversible. Confirm with the user first and list exactly what will go. Then work from the blueprint:
1. `delete_user` for each user whose only team is a blueprint team, except the platform administrator's own user. Their Keycloak accounts stay and can be removed in the Keycloak console.
   - For the platform administrator's user, call `update_user_access` with only its teams outside the blueprint. If it has none, it can't be deleted while its account holds `platform-admin`, and a team can't be deleted while it's a user's last team. Keep that one blueprint team, and tell the user.
2. `delete_database(database, confirm_name=<name>)` for each blueprint database. This destroys all its tables and shares.
3. `delete_team` for each blueprint team.

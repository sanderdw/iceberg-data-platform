import { CopilotChat, CopilotKitProvider, useAgent, useConfigureSuggestions } from "@copilotkit/react-core/v2";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { readable } from "./failure";
import { api, CSRF, environmentName, figure, metricName, VERDICTS, type Model, type Plan } from "./api";
import { AccountMenu, teams } from "./components/AccountMenu";
import { AppsMenu, type Apps } from "./components/AppsMenu";
import { Cited } from "./components/Cited";
import { Notice } from "./components/Icon";
import { Report } from "./components/Report";
import { SettingsLink, SettingsPage, type Membership } from "./components/Settings";
import { PlanDock, useGenerativeUI, useTellFinished } from "./generative";
import { useOpenGenerativeUIConfig } from "./openGenUI";

type Session = { authenticated: boolean; user?: string };
export type Me = { apps?: Apps; extension: string; memberships: Membership[] };
const RETURN_KEY = "ml-return-hash";
const THREAD_KEY = "ml-thread";
// Getting started, in the account menu: Machine Learning's page in the platform's documentation.
const GUIDE = "https://sanderdw.github.io/iceberg-data-platform/machine-learning/";
// On a phone the column stacks above the chat, so Your plans starts folded.
const phone = () => typeof matchMedia === "function" && matchMedia("(max-width: 700px)").matches;

// #/settings or #/settings/<option>, with ?team= for the team to scroll to.
function route() {
  const [path, query] = location.hash.slice(1).split("?");
  const parts = path.split("/").filter(Boolean);
  return { parts, query: new URLSearchParams(query ?? "") };
}

// The chat's thread, one per browser tab and person: after a reload the chat connects to it again and the runtime
// replays the conversation. A new conversation is a new thread.
function useThread(user: string) {
  const [thread, setThread] = useState(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(THREAD_KEY) ?? "null") as { user?: string; thread?: string } | null;
      if (saved?.user === user && typeof saved.thread === "string") return saved.thread;
    } catch {
      /* Start a new one. */
    }
    return crypto.randomUUID();
  });
  useEffect(() => {
    try {
      sessionStorage.setItem(THREAD_KEY, JSON.stringify({ user, thread }));
    } catch {
      /* Without storage a reload starts a new conversation. */
    }
  }, [user, thread]);
  return [thread, useCallback(() => setThread(crypto.randomUUID()), [])] as const;
}

export function useRoute() {
  const [current, setCurrent] = useState(route);
  useEffect(() => {
    const changed = () => setCurrent(route());
    addEventListener("hashchange", changed);
    return () => removeEventListener("hashchange", changed);
  }, []);
  return current;
}

// The header every portal and extension shares: brand, navigation, then Settings, Apps and the account menu.
export function Header({ nav, children, user, details, signOut }: {
  nav?: ReactNode; children?: ReactNode; user?: string; details?: string[]; signOut?: () => Promise<void>;
}) {
  return (
    <header className="header site">
      <a className="brand" href="/"><img src="/favicon.svg" alt="" />iceberg<span>Machine Learning</span></a>
      {nav}
      <div className="header-actions">
        {children}
        <AccountMenu name={user} details={details} guide={user ? GUIDE : undefined} signOut={signOut} />
      </div>
    </header>
  );
}

export function App() {
  const [session, setSession] = useState<Session>();
  const [error, setError] = useState<string>();
  const openGenUI = useOpenGenerativeUIConfig();
  useEffect(() => {
    api<Session>("/api/session").then(setSession, (e: Error) => setError(e.message));
    try {
      const saved = sessionStorage.getItem(RETURN_KEY);
      if (saved && !location.hash) location.hash = saved;
      sessionStorage.removeItem(RETURN_KEY);
    } catch {
      /* Storage can be blocked; the deep link is a convenience. */
    }
  }, []);
  if (error || !session) {
    return (
      <>
        <Header />
        <main className="initial">{error ? <Notice error>{error}</Notice> : <p className="loading">Loading…</p>}</main>
      </>
    );
  }
  if (!session.authenticated) return <SignIn />;
  return (
    <CopilotKitProvider runtimeUrl="/api/copilotkit" headers={CSRF} agentId="teacher" useSingleEndpoint={false}
      enableInspector={false} openGenerativeUI={openGenUI}>
      <Workspace user={session.user ?? ""} />
    </CopilotKitProvider>
  );
}

function SignIn() {
  const signIn = () => {
    try {
      if (location.hash) sessionStorage.setItem(RETURN_KEY, location.hash);
    } catch {
      /* Continue without the deep link. */
    }
    location.href = "/auth/login";
  };
  return (
    <>
      <Header />
      <main id="login-screen">
        <section className="login">
          <p className="eyebrow">Your data, and a model you understand</p>
          <h1>Machine Learning</h1>
          <p className="lead">Tell the agent what you want to know in advance. It looks at your table, proposes a plan, trains and
            evaluates a model, and explains every step.</p>
          <button type="button" className="button primary wide" onClick={signIn}>Sign in with Keycloak <span aria-hidden="true">↗</span></button>
          <p className="hint">Use your linked Keycloak account.</p>
        </section>
        <aside className="intro">
          <p className="eyebrow">From question to predictions</p>
          <h2>Every claim points to what the data shows.</h2>
          <p>The extension's own code profiles, trains and judges the model. The agent explains, and cites the findings
            it rests on.</p>
          <ol>
            <li>Pick a table and answer five questions</li>
            <li>Read the briefing and approve the plan</li>
            <li>Read the report, then score a table</li>
          </ol>
        </aside>
      </main>
    </>
  );
}

function Workspace({ user }: { user: string }) {
  const [me, setMe] = useState<Me>();
  const { parts, query } = useRoute();
  const page = parts[0] === "settings" ? "settings" : parts[0] === "models" ? "models" : "chat";
  useEffect(() => {
    api<Me>("/api/v1/me").then(setMe, () => undefined);
  }, []);
  const signOut = async () => {
    const { logoutUrl } = await api<{ logoutUrl: string }>("/auth/logout", { method: "POST" });
    location.href = logoutUrl;
  };
  const nav = (
    <nav aria-label="Machine Learning">
      <a className="nav-item" href="#/" aria-current={page === "chat" ? "page" : undefined}>Chat</a>
      <a className="nav-item" href="#/models" aria-current={page === "models" ? "page" : undefined}>Models</a>
    </nav>
  );
  return (
    <>
      <Header nav={nav} user={user} details={teams(me?.memberships)} signOut={signOut}>
        <SettingsLink current={page === "settings"} />
        <AppsMenu apps={me?.apps} current={me?.extension ?? ""} />
      </Header>
      {page === "settings" && (
        <main id="settings-screen">
          {me ? <SettingsPage memberships={me.memberships} focusTeam={query.get("team")} section={parts[1] ?? null} />
            : <p className="loading">Loading your teams…</p>}
        </main>
      )}
      {page === "models" && (
        <main id="models-screen">{parts[1] ? <Report key={parts[1]} id={parts[1]} /> : <ModelList />}</main>
      )}
      {/* Hidden, not removed, on the other pages: the conversation stays. */}
      <Chat user={user} hidden={page !== "chat"} />
    </>
  );
}

function Chat({ user, hidden }: { user: string; hidden: boolean }) {
  useGenerativeUI();
  const tellFinished = useTellFinished();
  // The chat and the generative components (the plan card telling the agent a run finished) share the one
  // "teacher" agent; the chat sets its thread on it.
  const { agent } = useAgent({ agentId: "teacher" });
  const [thread, newThread] = useThread(user);
  // A run that fails ends in RUN_ERROR, with a plain sentence from the agent endpoint; it stays until the next run.
  const [failure, setFailure] = useState<string>();
  const started = (agent.messages?.length ?? 0) > 0;
  useEffect(() => {
    if (agent.isRunning) setFailure(undefined);
  }, [agent.isRunning]);
  // Checked again when the chat starts: a conversation replayed after a reload has messages, so no suggestions.
  useConfigureSuggestions({
    consumerAgentId: "teacher",
    available: "before-first-message",
    suggestions: [
      { title: "Predict something from a table", message: "I want to predict something from one of my tables." },
      { title: "How does this work?", message: "How do you build a model with me, step by step?" },
    ],
  }, [started]);
  const clear = useCallback(() => {
    agent.abortRun();
    agent.setMessages([]);
    agent.setState({});
    newThread();
    setFailure(undefined);
  }, [agent, newThread]);
  return (
    <main id="workspace-screen" className={started ? "started" : undefined} hidden={hidden}>
      {/* Before the first question the page introduces itself; after it the chat takes the full height. */}
      {!started && (
        <section className="workspace-heading">
          <div>
            <p className="eyebrow">Machine Learning</p>
            <h1>Build a model</h1>
            <p className="lead">Pick a table and say what you want to know in advance. The agent interviews you, looks at the data,
              proposes a plan you approve, and explains the model it trains.</p>
          </div>
        </section>
      )}
      <div className="workbench">
        {/* The conversation's plan, its Approve button and its training stay in this column while the agent writes. */}
        <aside className="catalog" aria-label="Plans">
          <button type="button" className="button quiet new-conversation" onClick={clear} disabled={!started}>New conversation</button>
          <PlanDock key={`dock-${thread}`} onFinished={tellFinished} />
          <Work />
        </aside>
        <section className="chat" aria-label="Chat">
          {failure && <Notice error>{failure}</Notice>}
          <CopilotChat key={`chat-${thread}`} threadId={thread} agentId="teacher"
            onError={(event) => {
              // The prop's type also admits a div's onError; the chat only calls it with a run's error.
              if ("error" in event) setFailure(readable(event.error.message));
            }}
            messageView={{ assistantMessage: { markdownRenderer: Cited } }}
            labels={{
              chatInputPlaceholder: "What would you like to predict?",
              chatDisclaimerText: "The extension's code computes every finding and figure; the agent explains them and cites its sources.",
            }} />
        </section>
      </div>
    </main>
  );
}

function Work() {
  const [plans, setPlans] = useState<Plan[]>();
  const [open, setOpen] = useState(() => !phone());
  const load = useCallback(() => {
    api<{ plans: Plan[] }>("/api/v1/plans").then((found) => setPlans(found.plans), () => setPlans([]));
  }, []);
  useEffect(() => {
    load();
    const timer = setInterval(load, 15000);
    return () => clearInterval(timer);
  }, [load]);
  return (
    <details className="work-fold" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="work-title">Your plans{plans ? ` (${plans.length})` : ""}</summary>
      {!plans ? <p className="loading">Loading your plans…</p> : plans.length === 0 ? <p className="hint">No plans yet.</p> : (
        <ul className="plain work">
          {plans.map((plan) => (
            <li key={plan.id}>
              <strong>{plan.name}</strong>
              <small>{environmentName(plan.environment)} · version {plan.version}</small>
              {plan.latestModel && (
                <a className={`verdict verdict-${plan.latestModel.verdict}`} href={`#/models/${plan.latestModel.id}`}>
                  {VERDICTS[plan.latestModel.verdict]}
                </a>
              )}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

function ModelList() {
  const [models, setModels] = useState<Model[]>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    api<{ models: Model[] }>("/api/v1/models").then((found) => setModels(found.models), (e: Error) => setError(e.message));
  }, []);
  return (
    <>
      <section className="workspace-heading"><div><p className="eyebrow">Machine Learning</p>
        <h1>Models{models ? <> <span className="count">{models.length}</span></> : null}</h1></div></section>
      {error && <Notice error>{error}</Notice>}
      {!models && !error && <p className="loading">Loading the models…</p>}
      {models && (models.length === 0 ? (
        <div className="empty-state"><h3>No models yet</h3><p>Start in the chat: pick a table and say what you want to predict.</p>
          <a className="button" href="#/">Open the chat</a></div>
      ) : (
        <div className="table-scroll" role="region" aria-label="Models" tabIndex={0}>
          <table>
            <thead><tr><th>Model</th><th>Environment</th><th>Predicts</th><th>Verdict</th><th className="number">Test</th><th className="number">Skill</th></tr></thead>
            <tbody>{models.map((m) => (
              <tr key={m.id}>
                <td><a href={`#/models/${m.id}`}>{m.name}</a></td><td>{environmentName(m.environment)}</td><td><code>{m.target}</code></td>
                <td><span className={`verdict verdict-${m.verdict}`}>{VERDICTS[m.verdict]}</span></td>
                <td className="number">{metricName(m.metric)} {figure(m.testScore)}</td><td className="number">{figure(m.skill, 2)}</td>
              </tr>))}
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}

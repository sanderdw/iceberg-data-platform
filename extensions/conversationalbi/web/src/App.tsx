import { CopilotChat, CopilotKitProvider, useAgent, useConfigureSuggestions, useCopilotKit } from "@copilotkit/react-core/v2";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, CSRF, describeModel, sameRef, type ModelDescription, type ModelEntry, type ModelRef, type NotEnabled } from "./api";
import { AppsMenu, type Apps } from "./components/AppsMenu";
import { AccountMenu, teams } from "./components/AccountMenu";
import { SettingsLink, SettingsPage, type Membership } from "./components/Settings";
import { Icon } from "./components/Icon";
import { ModelGuide } from "./components/ModelGuide";
import { ModelPicker } from "./components/ModelPicker";
import { Notice } from "./components/Notice";
import { useGenerativeUI } from "./generative";
import { starterQuestions } from "./guide";

type Session = { authenticated: boolean; user?: string };
type Models = { semanticModels: ModelEntry[]; notEnabled: NotEnabled[] };
const RETURN_KEY = "cbi-return-hash";
const THREAD_KEY = "cbi-thread";
// On a phone the column of models stacks above the chat.
const phone = () => matchMedia("(max-width: 700px)").matches;

// A catalog link such as #/ask?database=db-…&namespace=["ai_flights"]&model=flights selects that model.
function deepLink(): ModelRef | null {
  const [path, query] = location.hash.slice(1).split("?");
  if (path !== "/ask" || !query) return null;
  const params = new URLSearchParams(query);
  try {
    const raw = params.get("namespace") ?? "[]";
    const namespace = raw.startsWith("[") ? (JSON.parse(raw) as string[]) : raw.split(".");
    const database = params.get("database"), name = params.get("model");
    return database && name && Array.isArray(namespace) ? { database, namespace, name } : null;
  } catch {
    return null;
  }
}

// #/settings or #/settings/<option>, with ?team= for the team to scroll to; anything else is the chat.
function settingsRoute(): { section: string | null; team: string | null } | null {
  const [path, query] = location.hash.slice(1).split("?");
  const parts = path.split("/").filter(Boolean);
  return parts[0] === "settings"
    ? { section: parts[1] ?? null, team: new URLSearchParams(query ?? "").get("team") } : null;
}

function useSettingsRoute() {
  const [route, setRoute] = useState(settingsRoute);
  useEffect(() => {
    const changed = () => setRoute(settingsRoute());
    addEventListener("hashchange", changed);
    return () => removeEventListener("hashchange", changed);
  }, []);
  return route;
}

type Me = { apps?: Apps; extension: string; memberships: Membership[] };

// Getting started, in the account menu: Conversational BI's page in the platform's documentation.
const GUIDE = "https://sanderdw.github.io/iceberg-data-platform/conversational-bi/";

// The header every portal and extension shares: brand, navigation, then Settings, Apps and the account menu (who is
// signed in, Getting started, the theme switch and Sign out). Asking questions needs only the read role, so there is
// no Read-only pill here.
function Header({ nav, children, user, details, signOut }: {
  nav?: ReactNode; children?: ReactNode; user?: string; details?: string[]; signOut?: () => Promise<void>;
}) {
  return (
    <header className="header">
      <a className="brand" href="/"><img src="/favicon.svg" alt="" />iceberg<span>Conversational BI</span></a>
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
    <CopilotKitProvider runtimeUrl="/api/copilotkit" headers={CSRF} agentId="analyst" useSingleEndpoint={false}
      enableInspector={false}>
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
          <span className="eyebrow">Your questions, governed answers</span>
          <h1 className="page-title">Conversational BI</h1>
          <p className="lead">Ask questions of your teams' semantic models and the data products shared with them.</p>
          <button type="button" className="button primary wide" onClick={signIn}>Sign in with Keycloak <span aria-hidden="true">↗</span></button>
          <p className="hint">Use your linked Keycloak account.</p>
        </section>
        <aside className="intro">
          <span className="eyebrow">From question to answer</span>
          <h2>Every answer is a query you can inspect</h2>
          <p>Metrics, joins and definitions come from the model's owner, not from the AI.</p>
          <ol>
            <li><span className="step" aria-hidden="true">1</span>Pick a semantic model</li>
            <li><span className="step" aria-hidden="true">2</span>Ask in plain language</li>
            <li><span className="step" aria-hidden="true">3</span>Check the query behind every chart</li>
          </ol>
        </aside>
      </main>
    </>
  );
}

type Described = { key: string; model?: ModelDescription; error?: string };

// The chat's thread, one per browser tab and person: after a reload the chat connects to it again and the runtime
// replays the conversation. Clearing it starts a new thread.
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
  return [thread, setThread] as const;
}

function Workspace({ user }: { user: string }) {
  useGenerativeUI();
  const { agent } = useAgent({ agentId: "analyst" });
  const { copilotkit } = useCopilotKit();
  const [models, setModels] = useState<Models>();
  const [apps, setApps] = useState<Me>();
  const settings = useSettingsRoute();
  const [problem, setProblem] = useState<string>();
  const [threadId, setThreadId] = useThread(user);
  const selected = (agent.state as { model?: ModelRef } | undefined)?.model ?? null;
  const current = models?.semanticModels.find((m) => sameRef(m.model, selected));
  // The full heading introduces a model; once the conversation starts it shrinks to one line.
  const started = (agent.messages?.length ?? 0) > 0;
  // The guide opens under the selected model; on a phone it waits to be asked for, so the chat stays near.
  const [guideOpen, setGuideOpen] = useState(() => !phone());
  const [described, setDescribed] = useState<Described>();
  const description = described && current && described.key === current.key ? described : undefined;
  const currentKey = current?.key;
  const currentRef = current?.model;
  // Loaded again with every model list load, so Refresh also shows what the owner changed since.
  useEffect(() => {
    if (!currentKey || !currentRef) return;
    let live = true;
    describeModel(currentRef).then(
      (model) => live && setDescribed({ key: currentKey, model }),
      (e: Error) => live && setDescribed({ key: currentKey, error: e.message }),
    );
    return () => {
      live = false;
    };
  }, [currentKey, models]);
  // Before the first question the chat offers the owner's examples, or questions built from the model; checked
  // again when the chat starts, so a conversation replayed after a reload shows none.
  const starters = description?.model ? starterQuestions(description.model) : [];
  useConfigureSuggestions({
    consumerAgentId: "analyst",
    available: "before-first-message",
    suggestions: current
      ? starters.map((q) => ({ title: q, message: q }))
      : [{ title: "Which data can I explore?", message: "Which semantic models can I ask about?" }],
  }, [current ? starters.join("\n") : null, started]);
  // A question from the guide goes to the chat as if typed; on a phone the page scrolls to the chat.
  const chat = useRef<HTMLElement>(null);
  const ask = useCallback((question: string) => {
    if (agent.isRunning) return;
    agent.addMessage({ id: crypto.randomUUID(), role: "user", content: question });
    copilotkit.runAgent({ agent }).catch(() => undefined);
    if (phone()) chat.current?.scrollIntoView({ block: "start" });
  }, [agent, copilotkit]);

  const select = useCallback(
    (entry: ModelEntry) => agent.setState({ ...(agent.state ?? {}), model: entry.model, lastResultId: null }),
    [agent],
  );
  const load = useCallback(() => {
    api<Models>("/api/v1/semantic-models").then(
      (found) => {
        setModels(found);
        setProblem(undefined);
        const linked = deepLink();
        const match = linked && found.semanticModels.find((m) => sameRef(m.model, linked));
        if (match) select(match);
        else if (linked) setProblem("The linked model is not available to your teams, or Conversational BI is not enabled for its environment.");
      },
      (e: Error) => setProblem(e.message),
    );
  }, [select]);
  useEffect(load, [load]);
  // The agent is stateless: every run sends the conversation it is given. Clearing stops a running
  // answer, empties the messages and starts a new thread, so nothing of it reaches the LLM again.
  // Switching threads resets the agent's state more than once, the last time when the connection to
  // the new thread replays it; the selected model is put back after each reset until the next question.
  const kept = useRef<ModelRef | null>(null);
  const [confirming, setConfirming] = useState(false);
  const clear = useCallback(() => {
    setConfirming(false);
    kept.current = selected;
    agent.abortRun();
    agent.setMessages([]);
    setThreadId(crypto.randomUUID());
  }, [agent, selected]);
  useEffect(() => {
    const subscription = agent.subscribe({
      onStateChanged: ({ state }) => {
        if (!kept.current || (state as { model?: ModelRef } | undefined)?.model) return;
        const model = kept.current;
        queueMicrotask(() => agent.setState({ ...(agent.state ?? {}), model, lastResultId: null }));
      },
      onMessagesChanged: ({ messages }) => {
        if (messages.length) kept.current = null;
      },
    });
    return () => subscription.unsubscribe();
  }, [agent]);
  // On a phone the page scrolls, the models come first and the chat is one screen high. Picking a
  // model scrolls to the chat. While the question field has focus, also after the keyboard resized the
  // page, the chat fills the screen with the field at the bottom.
  const picked = useRef(false);
  const pick = useCallback((entry: ModelEntry) => {
    picked.current = phone();
    select(entry);
  }, [select]);
  // After the render: the heading above the chat grows with the selected model's details.
  useEffect(() => {
    if (!picked.current || !selected) return;
    picked.current = false;
    const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
    chat.current?.scrollIntoView({ block: "start", behavior: smooth ? "smooth" : "auto" });
  }, [selected]);
  useEffect(() => {
    const fit = () => {
      const section = chat.current;
      // Only for the field: scrolling when a button takes focus would move it away from the tap.
      const field = document.activeElement;
      if (section && phone() && field instanceof HTMLTextAreaElement && section.contains(field)) {
        section.scrollIntoView({ block: "end" });
      }
    };
    const section = chat.current;
    section?.addEventListener("focusin", fit);
    addEventListener("resize", fit);
    return () => {
      section?.removeEventListener("focusin", fit);
      removeEventListener("resize", fit);
    };
  }, []);
  useEffect(() => {
    api<Me>("/api/v1/me").then((me) => setApps(me), () => undefined);
  }, []);

  const signOut = async () => {
    const { logoutUrl } = await api<{ logoutUrl: string }>("/auth/logout", { method: "POST" });
    location.href = logoutUrl;
  };

  const nav = (
    <nav aria-label="Conversational BI">
      <button type="button" className="nav-item" aria-current={settings ? undefined : "page"}
        onClick={() => { if (settings) location.hash = "#/"; }}>Ask</button>
    </nav>
  );

  return (
    <>
      <Header nav={nav} user={user} details={teams(apps?.memberships)} signOut={signOut}>
        <SettingsLink current={!!settings} />
        <AppsMenu apps={apps?.apps} current={apps?.extension ?? ""} />
      </Header>
      {settings && (
        <main id="settings-screen">
          {apps ? <SettingsPage memberships={apps.memberships} focusTeam={settings.team} section={settings.section} onChange={load} />
            : <p className="loading">Loading the settings…</p>}
        </main>
      )}
      {/* Hidden, not removed, on the Settings page: the conversation stays. */}
      <main id="workspace-screen" className={started ? "started" : undefined} hidden={!!settings}>
        {/* Before the first question the page introduces the model; after it the chat takes the full height. */}
        {!started && (
          <section className="workspace-heading">
            <div>
              <span className="eyebrow">{current ? (current.shared ? "Shared semantic model" : "Team semantic model") : "Conversational BI"}</span>
              <h1 className="page-title">{current ? current.model.name : "Ask"}</h1>
              <p className="lead">{current
                ? "Ask about its metrics in plain language. Every answer shows the query, the join path and the metric definitions."
                : "Pick a semantic model of your team, or one shared with your team, and ask about its metrics."}</p>
            </div>
          </section>
        )}
        <div className="workbench">
          {/* The models, the selected one opened with its guide: the conversation's subject stays in this column. */}
          <aside className="catalog">
            {confirming && started ? (
              <div className="confirm" role="group" aria-label="Clear the conversation?">
                <span className="confirm-question">Clear the conversation?</span>
                <button type="button" className="button ghost" onClick={() => setConfirming(false)} autoFocus>Cancel</button>
                <button type="button" id="clear-confirm" className="button danger" onClick={clear}>Clear</button>
              </div>
            ) : (
              <button type="button" id="clear" className="button" onClick={() => setConfirming(true)} disabled={!started}>
                <Icon kind="plus" />New conversation
              </button>
            )}
            <div className="panel-heading">
              <h2>Models{models && <> <span className="count">{models.semanticModels.length}</span></>}</h2>
              <button type="button" id="refresh" className="icon-button" aria-label="Refresh models" title="Refresh models" onClick={load}><Icon kind="refresh" /></button>
            </div>
            {models ? (
              <ModelPicker models={models.semanticModels} notEnabled={models.notEnabled} selected={selected} onSelect={pick} onEnabled={load}
                detail={current && (
                  <>
                    <button type="button" className="text-button guide-toggle" aria-expanded={guideOpen} onClick={() => setGuideOpen(!guideOpen)}>
                      {guideOpen ? "Hide the guide" : "Show the guide"}
                    </button>
                    {guideOpen && <ModelGuide key={current.key} model={description?.model} error={description?.error} busy={agent.isRunning} onAsk={ask} />}
                  </>
                )} />
            ) : (
              <p className="loading">Loading the models…</p>
            )}
            {problem && <Notice error>{problem}</Notice>}
          </aside>
          <section className="chat" aria-label="Chat" ref={chat}>
            <CopilotChat key={threadId} threadId={threadId} agentId="analyst"
              labels={{
                chatInputPlaceholder: current ? `Ask about ${current.model.name}…` : "Select a model, or ask which data you can explore…",
                chatDisclaimerText: "Answers come from governed queries on the selected model. Check the query card for definitions and SQL.",
              }} />
          </section>
        </div>
      </main>
    </>
  );
}

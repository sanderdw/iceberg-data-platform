// What the chat shows for a run that failed. A RUN_ERROR's message is already a sentence; an HTTP error from the
// gateway or the runtime arrives as "HTTP 503: {"error": ...}", and a lost connection as a fetch error.
export function readable(message: string) {
  const body = /^HTTP \d+: (\{.*\})$/s.exec(message)?.[1];
  if (body) {
    try {
      const parsed = JSON.parse(body) as { error?: unknown };
      if (typeof parsed.error === "string") return parsed.error;
    } catch { /* not JSON: fall through */ }
  }
  if (/failed to fetch|networkerror|load failed|network/i.test(message))
    return "The chat cannot reach Machine Learning. Check your connection and send your message again.";
  if (!message || /^HTTP \d+/.test(message)) return "The agent stopped on an error. Send your message again, or start a new conversation.";
  return message;
}

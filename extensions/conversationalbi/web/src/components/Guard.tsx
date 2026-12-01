import { Component, type ReactNode } from "react";
import { Problem } from "./Frame";

// A generative card renders what the agent sends, while it still streams. When a card cannot render
// those arguments it shows the problem in its own place; it never takes the whole chat down with it.
export class Guard extends Component<{ children: ReactNode }, { error?: string }> {
  state: { error?: string } = {};

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error.message : String(error) };
  }

  render() {
    return this.state.error ? <Problem text={`This card could not be drawn: ${this.state.error}`} /> : this.props.children;
  }
}

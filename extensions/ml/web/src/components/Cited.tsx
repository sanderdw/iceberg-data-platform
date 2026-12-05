import { CopilotChatAssistantMessage } from "@copilotkit/react-core/v2";
import type { ComponentProps } from "react";
import { splitCitations } from "../citations";
import { EvidenceGroup } from "./Findings";

// Each paragraph is shown without its citation markers, with the findings it rests on as smart "Based on" chips
// that open a unified visual Bento evidence card underneath the paragraph.
type Props = ComponentProps<typeof CopilotChatAssistantMessage.MarkdownRenderer>;

export function Cited({ content, ...rest }: Props) {
  const Markdown = CopilotChatAssistantMessage.MarkdownRenderer;
  const parts = splitCitations(content ?? "");
  if (!parts.some((p) => p.cites.length)) return <Markdown content={content} {...rest} />;
  return (
    <div className="cited">
      {parts.map((part, i) => (
        <div className="cited-paragraph" key={i}>
          <Markdown content={part.text} {...rest} />
          {part.cites.length > 0 && <EvidenceGroup ids={part.cites} />}
        </div>
      ))}
    </div>
  );
}

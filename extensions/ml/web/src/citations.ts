// The agent cites findings as [F-3a9c1d-4]. A paragraph's text without the markers, and the ids it cites.
// An id the agent wrote another way, as (F-3a9c1d-4), "finding F-3a9c1d-4" or bare, becomes a citation too: the
// person never sees an id, only the chip below the paragraph that names the finding.
const ID_PATTERN = "F-[a-f0-9]{6}-\\d{1,4}";
const LIST = `${ID_PATTERN}(?:\\s*(?:,|and|&)\\s*${ID_PATTERN})*`;
const GROUP = new RegExp(`\\s*[[(]\\s*(?:(?:[Ss]ee|[Ff]indings?)\\s+)?${LIST}\\s*[\\])]`, "g");
// An id that starts a line or a list item, such as "- F-…: text": the line reads "- text".
const LEADING = new RegExp(`^(\\s*(?:[-*]|\\d+\\.)\\s+)?(?:[Ff]indings?\\s+)?${LIST}\\s*[:;,—–-]?[ \\t]*`, "gm");
// An id inside a sentence, such as "as F-… shows": it reads "as the finding below shows".
const BARE = new RegExp(`\\b(?:[Ff]indings?\\s+)?(${LIST})\\b`, "g");
const ID = new RegExp(ID_PATTERN, "g");

export function splitCitations(content: string): { text: string; cites: string[] }[] {
  return content.split(/\n\s*\n/).filter((p) => p.trim()).map((paragraph) => {
    const cites = [...new Set(paragraph.match(ID) ?? [])];
    if (!cites.length) return { text: paragraph.trimEnd(), cites };
    const text = paragraph.replace(GROUP, "").replace(LEADING, "$1")
      .replace(BARE, (_, ids: string) => ((ids.match(ID) ?? []).length > 1 ? "the findings below" : "the finding below"))
      .replace(/[ \t]+([.,;:!?)])/g, "$1").replace(/[ \t]{2,}/g, " ")
      .trimEnd();
    return { text, cites };
  });
}

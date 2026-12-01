// The agent cites findings as [F-3a9c1d-4]. A paragraph's text without the markers, and the ids it cites.
const CITATION = /\[((?:F-[a-f0-9]{6}-\d{1,4})(?:\s*,\s*F-[a-f0-9]{6}-\d{1,4})*)\]/g;
const ID = /F-[a-f0-9]{6}-\d{1,4}/g;

export function splitCitations(content: string): { text: string; cites: string[] }[] {
  return content.split(/\n\s*\n/).filter((p) => p.trim()).map((paragraph) => {
    const cites = [...new Set([...paragraph.matchAll(CITATION)].flatMap((m) => m[1].match(ID) ?? []))];
    return { text: paragraph.replace(CITATION, "").replace(/[ \t]+([.,;:])/g, "$1").replace(/[ \t]{2,}/g, " ").trimEnd(), cites };
  });
}

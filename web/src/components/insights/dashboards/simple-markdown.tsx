"use client";

/**
 * Sonara Insights (Phase 43): what a text widget says: headings, lists, bold, italic, code and links to https addresses.
 * It becomes React elements, never HTML, so nothing in a text can run; what isn't one of these is shown as it's written.
 */
import { Fragment, type ReactNode } from "react";

const INLINE = /\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*|_([^_\n]+)_|`([^`\n]+)`|\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)/g;

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > at) out.push(text.slice(at, m.index));
    const [whole, bold, bold2, italic, italic2, code, label, href] = m;
    const key = m.index;
    if (bold ?? bold2) out.push(<strong key={key}>{bold ?? bold2}</strong>);
    else if (italic ?? italic2) out.push(<em key={key}>{italic ?? italic2}</em>);
    else if (code)
      out.push(
        <code key={key} className="rounded bg-muted px-1 text-[0.9em]">
          {code}
        </code>,
      );
    else
      out.push(
        <a key={key} href={href} target="_blank" rel="noopener noreferrer nofollow" className="underline underline-offset-4">
          {label}
          <span className="sr-only"> (opens in a new tab)</span>
        </a>,
      );
    at = m.index + whole.length;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

/** `level`: the heading level of "#" in it. */
export function SimpleMarkdown({ text, level = 4 }: { text: string; level?: 3 | 4 }) {
  const blocks: ReactNode[] = [];
  let lines: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const endParagraph = () => {
    if (lines.length)
      blocks.push(
        <p key={blocks.length}>
          {lines.map((l, i) => (
            <Fragment key={i}>
              {i > 0 && <br />}
              {inline(l)}
            </Fragment>
          ))}
        </p>,
      );
    lines = [];
  };
  const endList = () => {
    if (list) {
      const Tag = list.ordered ? "ol" : "ul";
      blocks.push(
        <Tag key={blocks.length} className={list.ordered ? "list-decimal pl-5" : "list-disc pl-5"}>
          {list.items.map((item, i) => (
            <li key={i}>{inline(item)}</li>
          ))}
        </Tag>,
      );
    }
    list = null;
  };
  for (const raw of text.replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    const item = /^\s*(?:([-*])|(\d{1,3})[.)])\s+(.+)$/.exec(line);
    if (heading) {
      endParagraph();
      endList();
      const Tag = `h${Math.min(6, level + heading[1].length - 1)}` as "h4";
      blocks.push(
        <Tag key={blocks.length} className={heading[1].length === 1 ? "text-base font-semibold" : "font-semibold"}>
          {inline(heading[2])}
        </Tag>,
      );
    } else if (item) {
      endParagraph();
      const ordered = item[2] !== undefined;
      if (list && list.ordered !== ordered) endList();
      list ??= { ordered, items: [] };
      list.items.push(item[3]);
    } else if (!line.trim()) {
      endParagraph();
      endList();
    } else {
      endList();
      lines.push(line);
    }
  }
  endParagraph();
  endList();
  return (
    <div className="grid min-w-0 gap-2 text-sm text-pretty break-words" dir="auto">
      {blocks}
    </div>
  );
}

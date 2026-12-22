"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the code of a shader or MilkDrop layer. A plain text area with line numbers, Tab
 * that indents (Esc, then Tab leaves the field), the compiler's messages by line, and what the code can read beside it.
 * The preview compiles what is written after each pause; imported code waits for "Run".
 */
import { AlertCircle, Play } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { byteLength, LIMITS } from "@/lib/visualizer/scene/limits";
import type { CodeParam } from "@/lib/visualizer/scene/schema";
import { dialectNote, dialectOf, DIALECT_WORDS, indent, offsetOfLine, type ReferenceGroup } from "@/lib/viz-app/editor/shader";

const PAUSE_MS = 600;

export interface CodeEditorProps {
  label: string;
  value: string;
  language: CodeParam["language"];
  /** Written into the document after a pause (one undo step per pause). */
  onCommit(text: string): void;
  /** What the compiler said, by line of this text. */
  lines: readonly { line: number; message: string }[];
  /** Other problems of the layer (it was left out, it failed). */
  message?: string | null;
  /** What works differently from what the code's author meant (from the engine's reading of it). */
  notes?: readonly string[];
  /** Imported code that hasn't been run yet. */
  waiting: boolean;
  onRun(): void;
  reference: readonly ReferenceGroup[];
  problems?: readonly string[];
}

export function CodeEditor({ label, value, language, onCommit, lines, message, notes = [], waiting, onRun, reference, problems = [] }: CodeEditorProps) {
  const id = useId();
  const area = useRef<HTMLTextAreaElement>(null);
  const gutter = useRef<HTMLDivElement>(null);
  const [text, setText] = useState(value);
  const [from, setFrom] = useState(value);
  const leaving = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef({ text, onCommit, value });
  useEffect(() => {
    latest.current = { text, onCommit, value };
  });

  // Another value from outside (undo, a reset, another layer): it replaces what is shown.
  if (value !== from) {
    setFrom(value);
    if (value !== text) setText(value);
  }

  const flush = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    const { text: now, value: before, onCommit: commit } = latest.current;
    if (now !== before) commit(now);
  };
  // Write what's left when it closes.
  useEffect(() => () => flush(), []);

  const edit = (next: string) => {
    setText(next);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(flush, PAUSE_MS);
  };

  const count = useMemo(() => text.split("\n").length, [text]);
  const bad = useMemo(() => new Map(lines.map((l) => [l.line, l.message])), [lines]);
  const bytes = byteLength(text);
  const tooLong = bytes > LIMITS.code_bytes;
  const dialect = dialectOf(text, language);

  const goTo = (line: number) => {
    const el = area.current;
    if (!el) return;
    const at = offsetOfLine(el.value, line);
    el.focus();
    el.setSelectionRange(at, at);
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 18;
    el.scrollTop = Math.max(0, (line - 3) * lineHeight);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Escape") {
      leaving.current = true;
      return;
    }
    if (e.key === "Tab" && !leaving.current && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      const el = e.currentTarget;
      const next = indent(el.value, el.selectionStart, el.selectionEnd, e.shiftKey);
      edit(next.text);
      requestAnimationFrame(() => el.setSelectionRange(next.start, next.end));
      return;
    }
    if (e.key !== "Tab") leaving.current = false;
  };

  const describedBy = [`${id}-keys`, lines.length || message ? `${id}-errors` : null].filter(Boolean).join(" ");
  return (
    <div className="grid gap-3" data-testid="viz-code-editor">
      <div className="grid min-w-0 gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor={`${id}-area`} className="text-sm font-medium">
            {label}
            <span className="ml-2 text-xs font-normal text-muted-foreground">{DIALECT_WORDS[dialect]}</span>
          </label>
          <span className={cn("text-xs tabular-nums text-muted-foreground", tooLong && "text-destructive")}>
            {(bytes / 1024).toFixed(1)} of {LIMITS.code_bytes / 1024} KB
          </span>
        </div>
        {waiting && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/50 px-3 py-2 text-sm">
            <span>This code came with the preset from elsewhere. It isn&apos;t run until you say so: read it first.</span>
            <Button type="button" size="sm" onClick={onRun} data-testid="viz-code-run">
              <Play className="size-4" aria-hidden />
              Run
            </Button>
          </div>
        )}
        <div className="relative flex h-80 min-h-40 resize-y overflow-hidden rounded-md border border-input bg-background font-mono text-[0.8rem] leading-[1.45rem] focus-within:ring-2 focus-within:ring-ring">
          <div ref={gutter} aria-hidden className="w-11 shrink-0 select-none overflow-hidden border-r border-border bg-muted/40 py-2 text-right text-muted-foreground">
            {Array.from({ length: count }, (_, i) => (
              <div key={i} className={cn("pr-2", bad.has(i + 1) && "bg-destructive/15 font-semibold text-destructive")}>
                {i + 1}
              </div>
            ))}
            <div className="h-8" />
          </div>
          <textarea
            ref={area}
            id={`${id}-area`}
            value={text}
            onChange={(e) => edit(e.target.value)}
            onBlur={flush}
            onKeyDown={onKeyDown}
            onScroll={(e) => {
              if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop;
            }}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            wrap="off"
            aria-describedby={describedBy}
            aria-invalid={lines.length > 0 || tooLong || problems.length > 0 ? true : undefined}
            className="min-w-0 flex-1 resize-none overflow-auto bg-transparent px-3 py-2 outline-none [tab-size:2]"
          />
        </div>
        <p id={`${id}-keys`} className="text-xs text-muted-foreground">
          {dialectNote(dialect)} Tab indents; press Esc, then Tab, to leave the code. It runs in the preview after each pause.
        </p>
        {notes.length > 0 && (
          <ul className="grid gap-0.5 text-xs text-muted-foreground" aria-label="How it runs here">
            {notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
        <div id={`${id}-errors`} aria-live="polite" className="grid gap-1">
          {tooLong && <p className="text-[0.8rem] text-destructive">The code is longer than {LIMITS.code_bytes / 1024} KB and can&apos;t be saved.</p>}
          {problems.length > 0 && <p className="text-[0.8rem] text-destructive">{problems.join(" ")}</p>}
          {message && !lines.length && (
            <p className="flex items-start gap-1.5 text-[0.8rem] text-destructive">
              <AlertCircle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              {message}
            </p>
          )}
          {lines.length > 0 && (
            <ul className="grid gap-1" aria-label="What the compiler said">
              {lines.slice(0, 12).map((l, i) => (
                <li key={`${l.line}-${i}`}>
                  <button type="button" onClick={() => goTo(l.line)} className="flex w-full items-start gap-1.5 rounded-sm text-left text-[0.8rem] text-destructive outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                    <AlertCircle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                    <span>
                      <span className="font-medium">Line {l.line}:</span> {l.message}
                    </span>
                  </button>
                </li>
              ))}
              {lines.length > 12 && <li className="text-xs text-muted-foreground">And {lines.length - 12} more.</li>}
            </ul>
          )}
        </div>
      </div>
      {language === "glsl" && reference.length > 0 && (
        // Under the code, folded: the code keeps the whole width, and an author is one click from what it can read.
        <details className="rounded-md border border-border text-xs">
          <summary className="cursor-pointer rounded-md px-3 py-2 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">What the code can read</summary>
          <div className="grid gap-x-6 gap-y-3 px-3 pb-3 sm:grid-cols-2">
            {reference.map((group) => (
              <section key={group.title} className="grid content-start gap-1">
                <h4 className="font-medium text-foreground">{group.title}</h4>
                <dl className="grid gap-1">
                  {group.items.map((item) => (
                    <div key={item.name}>
                      <dt className="font-mono text-foreground">{item.name}</dt>
                      {item.text && <dd className="text-muted-foreground">{item.text}</dd>}
                    </div>
                  ))}
                </dl>
              </section>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

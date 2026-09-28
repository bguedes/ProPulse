/**
 * Source scanning for the contract tests: the files under `src`, and the string literals and
 * template text of a TypeScript source, comments skipped.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";

export const SRC = resolve(__dirname, "../src");

/** Every `.ts`/`.tsx` file under `dir`, as paths relative to `src`, with `/` separators. */
export function sourceFiles(dir: string = SRC): string[] {
  return readdirSync(dir, { recursive: true, encoding: "utf8" })
    .filter((path) => /\.tsx?$/.test(path))
    .map((path) => relative(SRC, join(dir, path)).split("\\").join("/"))
    .sort();
}

export function readSource(path: string): string {
  return readFileSync(join(SRC, path), "utf8");
}

export interface Literal {
  /** The literal's text; a template's expressions read as `{}`. */
  text: string;
  /** Where the literal starts in the source. */
  offset: number;
}

/** The end of the string literal opened by `quote` at `start`, past its closing quote. */
function stringEnd(source: string, start: number, quote: string): number {
  let at = start + 1;
  while (at < source.length && source[at] !== quote) at += source[at] === "\\" ? 2 : 1;
  return at + 1;
}

/** The end of a `${...}` expression opened at `start` (on the `$`), past its closing brace. */
function expressionEnd(source: string, start: number, found: Literal[]): number {
  let depth = 0;
  let at = start + 1;
  while (at < source.length) {
    const next = scanToken(source, at, found);
    if (next !== at) {
      at = next;
      continue;
    }
    const char = source[at];
    if (char === "{") depth += 1;
    if (char === "}") {
      depth -= 1;
      if (depth === 0) return at + 1;
    }
    at += 1;
  }
  return at;
}

/** The end of the template opened at `start`, collecting its text (and nested literals). */
function templateEnd(source: string, start: number, found: Literal[]): number {
  let text = "";
  let at = start + 1;
  while (at < source.length && source[at] !== "`") {
    if (source[at] === "\\") {
      text += source.slice(at, at + 2);
      at += 2;
    } else if (source.startsWith("${", at)) {
      text += "{}";
      at = expressionEnd(source, at, found);
    } else {
      text += source[at];
      at += 1;
    }
  }
  found.push({ text, offset: start });
  return at + 1;
}

/** Skip a comment or a literal starting at `at` (collecting literals); `at` when neither. */
function scanToken(source: string, at: number, found: Literal[]): number {
  if (source.startsWith("//", at)) {
    const end = source.indexOf("\n", at);
    return end === -1 ? source.length : end;
  }
  if (source.startsWith("/*", at)) {
    const end = source.indexOf("*/", at + 2);
    return end === -1 ? source.length : end + 2;
  }
  const char = source[at];
  if (char === '"' || char === "'") {
    const end = stringEnd(source, at, char);
    found.push({ text: source.slice(at + 1, end - 1), offset: at });
    return end;
  }
  if (char === "`") return templateEnd(source, at, found);
  return at;
}

/** Every string literal and template text of `source`, import specifiers excluded. */
export function literals(source: string): Literal[] {
  const found: Literal[] = [];
  let at = 0;
  while (at < source.length) {
    const next = scanToken(source, at, found);
    at = next === at ? at + 1 : next;
  }
  return found.filter((literal) => !/\bfrom\s*$/.test(source.slice(0, literal.offset)));
}

const DECLARATION =
  /^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:const|let|function|type|interface|enum|class)\b/gm;

/** The doc comment of the top-level declaration that holds `offset`, or an empty string. */
export function docCommentAt(source: string, offset: number): string {
  const starts = [...source.matchAll(DECLARATION)]
    .map((match) => match.index)
    .filter((start) => start <= offset);
  const start = starts[starts.length - 1];
  if (start === undefined) return "";
  return /\/\*\*(?:(?!\*\/)[\s\S])*\*\/\s*$/.exec(source.slice(0, start))?.[0] ?? "";
}

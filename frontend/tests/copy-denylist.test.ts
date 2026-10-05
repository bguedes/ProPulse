import { describe, expect, it } from "vitest";

import { copyViolations, ERROR_BANNER_TAG, GLOSSARY } from "../src/copy/denylist";
import { TOAST_COPY } from "../src/copy/toast";
import { docCommentAt, literals, readSource, sourceFiles } from "./source-scan";

/** The rules themselves are not copy: they name what they forbid. */
const RULES_FILE = "copy/denylist.ts";

const COPY_FILES = sourceFiles().filter(
  (path) => /^copy\/[^/]+\.ts$/.test(path) && path !== RULES_FILE,
);

/** Every rule a source breaks, as `file: "string" -> rules`, so a failure names both. */
function breaches(file: string, source: string): string[] {
  return literals(source).flatMap((literal) => {
    const banner = docCommentAt(source, literal.offset).includes(ERROR_BANNER_TAG);
    const broken = copyViolations(literal.text, banner);
    return broken.length === 0 ? [] : [`${file}: ${JSON.stringify(literal.text)} -> ${broken.join(", ")}`];
  });
}

describe("the copy denylist, app-wide", () => {
  it("scans every copy file", () => {
    expect(COPY_FILES).toEqual(
      expect.arrayContaining([
        "copy/cost.ts",
        "copy/fallback.ts",
        "copy/offers.ts",
        "copy/onboarding.ts",
        "copy/shell.ts",
        "copy/toast.ts",
      ]),
    );
    const source = readSource("copy/offers.ts");
    const texts = literals(source).map((literal) => literal.text);
    expect(texts).toContain("Watched offers");
    expect(texts).toContain("Offers not loaded: {}.");
    expect(texts).not.toContain("../api/offers");
    const banner = literals(source).find((literal) => literal.text === "Offers not loaded: {}.");
    expect(docCommentAt(source, banner?.offset ?? 0)).toContain(ERROR_BANNER_TAG);
    const plain = literals(source).find((literal) => literal.text === "Watched offers");
    expect(docCommentAt(source, plain?.offset ?? 0)).not.toContain(ERROR_BANNER_TAG);
  });

  it("lets only the page-acted sentence of the driver banners end with !", () => {
    const source = readSource("copy/fallback.ts");
    const loud = literals(source).filter((literal) => literal.text.includes("!"));
    expect(loud.map((literal) => literal.text)).toEqual([
      "La page a peut-être envoyé le formulaire toute seule ; vérifie sur le site de l'employeur avant de marquer quoi que ce soit !",
    ]);
    expect(docCommentAt(source, loud[0]?.offset ?? 0)).toContain(ERROR_BANNER_TAG);
  });

  it.each(COPY_FILES)("finds no breach in %s", (file) => {
    expect(breaches(file, readSource(file))).toEqual([]);
  });

  it("imports nothing outside src/copy, and nothing of the recruiter-facing tone gate", () => {
    const source = readSource(RULES_FILE);
    const imports = [...source.matchAll(/^import[^;]*from\s+["']([^"']+)["']/gm)].map((m) => m[1]);
    expect(imports.every((path) => path?.startsWith("./") === true)).toBe(true);
    expect(imports.some((path) => path?.includes("tone") === true)).toBe(false);
  });
});

describe("the copy rules", () => {
  it.each([
    ["We found 3 Offers.", "first-person-plural"],
    ["Our pick", "first-person-plural"],
    ["Tell us more", "first-person-plural"],
    ["Let's find you a job", "lets"],
    ["Offer saved 🎉", "emoji"],
    ["⭐ Dream file", "emoji"],
    ["Done!", "exclamation"],
    ["Congrats, the Offer is in", "celebration"],
    ["Hang tight while the Scorer runs", "progress-theatre"],
    ["Almost there", "progress-theatre"],
    ["A passionate, results-driven architect", "hype"],
    ["Press copy package", "glossary-casing"],
    ["The application brief is ready", "glossary-casing"],
    ["Copy package", "glossary-casing"],
  ])("rejects %j (%s)", (text, rule) => {
    expect(copyViolations(text)).toContain(rule);
  });

  it.each([
    "Offers not loaded: the encrypted store failed.",
    "US remote, Paris hybrid",
    "Copy Package",
    "Application Brief",
    "Watcher running…",
    "status: busy",
    "⭑ Dream file",
    "⭒ Dream file",
  ])("accepts %j", (text) => {
    expect(copyViolations(text)).toEqual([]);
  });

  it("lets error-banner copy, and only it, end with a single !", () => {
    expect(copyViolations("Watcher unreachable!", true)).toEqual([]);
    expect(copyViolations("Watcher unreachable!")).toEqual(["exclamation"]);
    expect(copyViolations("Watcher! unreachable.", true)).toEqual(["exclamation"]);
    expect(copyViolations("Watcher unreachable!!", true)).toEqual(["exclamation"]);
  });

  it("carries the glossary verbatim", () => {
    expect(GLOSSARY).toEqual([
      "Offer",
      "Application",
      "Application Package",
      "Application Brief",
      "Ensemble",
      "Judge",
      "Copy Package",
      "Watcher",
      "Scorer",
      "ATS",
    ]);
  });

  it("fails the scan on a broken copy file, naming the file and the string", () => {
    const source = [
      'export const A = "We ship it";',
      'export const B = "Saved!";',
      'export const C = "Offer ✅";',
      "export function d(n: number): string {",
      "  return `Press copy package on ${n}`;",
      "}",
      "/** @errorBanner */",
      'export const E = "Watcher unreachable!";',
    ].join("\n");

    expect(breaches("copy/broken.ts", source)).toEqual([
      'copy/broken.ts: "We ship it" -> first-person-plural',
      'copy/broken.ts: "Saved!" -> exclamation',
      'copy/broken.ts: "Offer ✅" -> emoji',
      'copy/broken.ts: "Press copy package on {}" -> glossary-casing',
    ]);
  });

  it("does not let a declaration inherit the previous one's @errorBanner tag", () => {
    const source = [
      "/** @errorBanner */",
      "export function unreachable(): string {",
      '  return "Watcher unreachable!";',
      "}",
      "export async function saved(): Promise<string> {",
      '  return "Saved!";',
      "}",
      "export default function done(): string {",
      '  return "Done!";',
      "}",
      "  export enum Mood {",
      '    Loud = "Loud!",',
      "  }",
    ].join("\n");

    expect(breaches("copy/async.ts", source)).toEqual([
      'copy/async.ts: "Saved!" -> exclamation',
      'copy/async.ts: "Done!" -> exclamation',
      'copy/async.ts: "Loud!" -> exclamation',
    ]);
  });

  it("keeps the reserved toast copy clean too", () => {
    for (const text of TOAST_COPY) expect(copyViolations(text)).toEqual([]);
  });
});

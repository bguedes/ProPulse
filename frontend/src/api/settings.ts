/**
 * Bruno's interface settings: `GET` and `PUT /api/settings/ui`.
 *
 * Every type comes from `schema.ts`, generated from the app's OpenAPI schema
 * (`npm run gen:api`); none is written by hand here.
 */
import { NO_ANSWER, UNREADABLE } from "../copy/shell";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type Theme = Schemas["Theme"];
export type UiSettings = Schemas["UiSettings"];
export type ThemeChoice = Schemas["ThemeChoice"];
type UiSettingsEnvelope = Schemas["UiSettingsEnvelope"];
type ThemeChoiceEnvelope = Schemas["ThemeChoiceEnvelope"];
type ApiError = Schemas["ApiError"];

export const SETTINGS_UI_PATH = "/api/settings/ui" satisfies keyof paths;
export const CLIENT_HEADER = "X-ProPulse-Client";
export const CLIENT_VALUE = "app";
/** Every theme, exhaustively: adding one to the schema fails the type-check here. */
const THEME_SET = { daylight: true, lamplight: true } as const satisfies Record<Theme, true>;
export const THEMES = Object.keys(THEME_SET) as readonly Theme[];

export type Fetcher = (input: string, init?: RequestInit) => Promise<Response>;

/** A request the app refused or could not serve; `message` names the remedy. */
export class SettingsError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "SettingsError";
    this.code = code;
  }
}

export function isTheme(value: unknown): value is Theme {
  return typeof value === "string" && Object.hasOwn(THEME_SET, value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asError(value: unknown): ApiError | null {
  if (!isRecord(value)) return null;
  const { code, message } = value;
  return typeof code === "string" && typeof message === "string" ? { code, message } : null;
}

function unreadable(): SettingsError {
  return new SettingsError("unreadable", UNREADABLE);
}

async function send(fetcher: Fetcher, init: RequestInit): Promise<Record<string, unknown>> {
  let response: Response;
  try {
    response = await fetcher(SETTINGS_UI_PATH, init);
  } catch {
    throw new SettingsError("unreachable", NO_ANSWER);
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw unreadable();
  }
  if (!isRecord(body)) throw unreadable();
  if (!response.ok || body["ok"] !== true) {
    const error = asError(body["error"]);
    throw error === null ? unreadable() : new SettingsError(error.code, error.message);
  }
  return body;
}

/** The stored preferences; `theme` is `null` until Bruno picks one. */
export async function readUiSettings(fetcher: Fetcher = fetch): Promise<UiSettings> {
  const body = await send(fetcher, { method: "GET", headers: { Accept: "application/json" } });
  const data: unknown = (body as Partial<UiSettingsEnvelope>).data;
  if (!isRecord(data)) throw unreadable();
  const theme = data["theme"];
  if (theme !== null && !isTheme(theme)) throw unreadable();
  return { theme };
}

/** Store an explicit pick; resolves with the stored pick. */
export async function saveTheme(theme: Theme, fetcher: Fetcher = fetch): Promise<ThemeChoice> {
  const choice: ThemeChoice = { theme };
  const body = await send(fetcher, {
    method: "PUT",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      [CLIENT_HEADER]: CLIENT_VALUE,
    },
    body: JSON.stringify(choice),
  });
  const data: unknown = (body as Partial<ThemeChoiceEnvelope>).data;
  if (!isRecord(data)) throw unreadable();
  const stored = data["theme"];
  if (!isTheme(stored)) throw unreadable();
  return { theme: stored };
}

/**
 * Bruno's interface settings: `GET` and `PUT /api/settings/ui`, and the first-run welcome flag,
 * `PUT /api/settings/ui/welcomed` (story 2.8).
 *
 * Every type comes from `schema.ts`, generated from the app's OpenAPI schema
 * (`npm run gen:api`); none is written by hand here. Every request goes through `requestData`,
 * so it has the shared deadline, fails with an `ApiRequestError`, and a cost-cap refusal is
 * announced like any other client's.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type Theme = Schemas["Theme"];
export type UiSettings = Schemas["UiSettings"];
export type ThemeChoice = Schemas["ThemeChoice"];

export const SETTINGS_UI_PATH = "/api/settings/ui" satisfies keyof paths;
/** Every theme, exhaustively: adding one to the schema fails the type-check here. */
const THEME_SET = { daylight: true, lamplight: true } as const satisfies Record<Theme, true>;
export const THEMES = Object.keys(THEME_SET) as readonly Theme[];

export function isTheme(value: unknown): value is Theme {
  return typeof value === "string" && Object.hasOwn(THEME_SET, value);
}

/** The stored preferences; `theme` is `null` until Bruno picks one. */
export async function readUiSettings(fetcher: Fetcher = fetch): Promise<UiSettings> {
  const data = await requestData(fetcher, SETTINGS_UI_PATH, readInit());
  if (!isRecord(data)) throw unreadable();
  const theme = data["theme"];
  if (theme !== null && !isTheme(theme)) throw unreadable();
  return { theme };
}

/** Store an explicit pick; resolves with the stored pick. */
export async function saveTheme(theme: Theme, fetcher: Fetcher = fetch): Promise<ThemeChoice> {
  const choice: ThemeChoice = { theme };
  const data = await requestData(fetcher, SETTINGS_UI_PATH, writeInit("PUT", choice));
  if (!isRecord(data)) throw unreadable();
  const stored = data["theme"];
  if (!isTheme(stored)) throw unreadable();
  return { theme: stored };
}

export const WELCOMED_PATH = "/api/settings/ui/welcomed" satisfies keyof paths;

/** Record that the first-run welcome line was shown (`PUT /api/settings/ui/welcomed`). */
export async function saveWelcomed(fetcher: Fetcher = fetch): Promise<void> {
  await requestData(fetcher, WELCOMED_PATH, writeInit("PUT"));
}

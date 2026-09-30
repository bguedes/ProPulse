/**
 * Copy Package (story 3.10): `POST /api/offers/{ref}/package` freezes the Offer's package on
 * the server (story 3.10A) and answers the block to copy, the frozen version's files and its
 * `package_version`. The browser writes the block to the clipboard; the server never does.
 *
 * The request goes through `requestData`, so the client header, the deadline and the refusals
 * (the cost cap modal included) behave as on every other request; the answer is checked before
 * it is used. The call is injectable (`PackageApi`), so a test stubs it.
 */
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

export type PackageFrozen = components["schemas"]["PackageFrozen"];

const PACKAGE_PATH = "/api/offers/{ref}/package" satisfies keyof paths;

export function copyPackagePath(ref: number): string {
  return PACKAGE_PATH.replace("{ref}", String(ref));
}

function isText(value: unknown): value is string {
  return typeof value === "string" && value !== "";
}

/** A version the server froze: an integer from 1. */
export function isPackageVersion(value: unknown): value is number {
  return Number.isInteger(value) && (value as number) >= 1;
}

export function isPackageFrozen(value: unknown): value is PackageFrozen {
  return (
    isRecord(value) &&
    isText(value["block"]) &&
    isText(value["host_path"]) &&
    isText(value["pdf_host_path"]) &&
    isPackageVersion(value["package_version"]) &&
    typeof value["created"] === "boolean"
  );
}

/**
 * Freeze the package of Offer `ref` and resolve with what to copy. The server reads the edits
 * it stores: the caller sends the pending ones first (`flushAll`).
 */
export async function copyPackage(ref: number, fetcher: Fetcher = fetch): Promise<PackageFrozen> {
  const data = await requestData(fetcher, copyPackagePath(ref), writeInit("POST"));
  if (!isPackageFrozen(data)) throw unreadable();
  return data;
}

export interface PackageApi {
  copy: (ref: number) => Promise<PackageFrozen>;
}

/** The API over `fetcher`: the only request the Copy Package button sends. */
export function packageApi(fetcher: Fetcher): PackageApi {
  return { copy: (ref) => copyPackage(ref, fetcher) };
}

export const SERVER_PACKAGE: PackageApi = packageApi((input, init) => fetch(input, init));

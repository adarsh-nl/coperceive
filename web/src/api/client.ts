import createClient from "openapi-fetch";
import type { paths } from "./schema";

export type Job = {
  id: number;
  name: string;
  argv: string;
  status: string;
  output: string;
  created_us: number;
};

export function apiBase(): string {
  if (typeof sessionStorage !== "undefined") {
    const origin = sessionStorage.getItem("coperceive-origin");
    if (origin && !origin.startsWith("tauri://")) {
      return origin.replace(/\/$/, "");
    }
  }

  const base = new URL(".", document.baseURI).href.replace(/\/$/, "");
  if (base.startsWith("tauri://")) {
    if (typeof sessionStorage !== "undefined") {
      const origin = sessionStorage.getItem("coperceive-origin");
      if (origin && !origin.startsWith("tauri://")) {
        return origin.replace(/\/$/, "");
      }
    }
  }
  return base;
}

export function authHeaders(token: string): Record<string, string> {
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

export function clientFor(token: string) {
  return createClient<paths>({ baseUrl: apiBase(), headers: authHeaders(token) });
}

export function isJob(value: unknown): value is Job {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Record<string, unknown>;
  return (
    typeof row.id === "number" &&
    typeof row.name === "string" &&
    typeof row.argv === "string" &&
    typeof row.status === "string" &&
    typeof row.output === "string" &&
    typeof row.created_us === "number"
  );
}

export async function errorDetail(response: Response): Promise<string> {
  return (await requestError(response)).message;
}

/** A refused request: the server's text, and the request field it refused when it names one. */
export class RequestError extends Error {
  readonly field: string | null;

  constructor(message: string, field: string | null) {
    super(message);
    this.name = "RequestError";
    this.field = field;
  }
}

export async function requestError(response: Response): Promise<RequestError> {
  try {
    const body = (await response.json()) as { detail?: unknown; field?: unknown };
    if (typeof body.detail === "string") {
      return new RequestError(body.detail, typeof body.field === "string" ? body.field : null);
    }
  } catch {
    // The body was not JSON.
  }
  return new RequestError(`HTTP ${response.status}`, null);
}

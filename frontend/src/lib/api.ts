"use client";

import { useState } from "react";
import useSWR, { type SWRConfiguration } from "swr";
import type { Session } from "./types";

export const SESSION = "/api/session";

/** A refusal of the server (or no server): `message` is a sentence for the user. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

// The session's token, sent back with every change. It is replaced whenever the
// session is read, which the shell does before any page can post.
let csrf = "";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { credentials: "same-origin", ...init });
  } catch {
    throw new ApiError("The server cannot be reached. Check your connection, then try again.", 0);
  }
  const body: unknown = await response.json().catch(() => null);
  const fields = body !== null && typeof body === "object" ? (body as Record<string, unknown>) : {};
  if (!response.ok || body === null) {
    const detail = typeof fields.detail === "string" ? fields.detail : "";
    throw new ApiError(detail || `The server could not answer (error ${response.status}). Try again.`, response.status, fields);
  }
  return body as T;
}

export async function read<T>(path: string): Promise<T> {
  const data = await request<T>(path);
  if (path === SESSION) csrf = (data as Session).csrf;
  return data;
}

export function send<T = { ok: true }>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify(body),
  });
}

/** Read an API address and keep it fresh. `null` reads nothing. */
export function useApi<T>(path: string | null, options?: SWRConfiguration<T, ApiError>) {
  return useSWR<T, ApiError>(path, read, options);
}

/** One button's work: runs it once at a time and keeps the sentence of a refusal. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    setError(null);
    try {
      await work();
      return true;
    } catch (reason) {
      setError(reason instanceof ApiError ? reason : new ApiError("Something went wrong. Reload the page and try again.", 0));
      return false;
    } finally {
      setBusy(false);
    }
  }

  return { busy, error, run };
}

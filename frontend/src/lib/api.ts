import type { AuthSession, AuthTokenResponse } from "./types";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/+$/, "") ||
  "http://127.0.0.1:8000/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;
  readonly details?: unknown;

  constructor(
    message: string,
    status: number,
    code: string,
    requestId?: string,
    details?: unknown,
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

export function parseApiErrorPayload(
  status: number,
  data: Record<string, unknown> | null,
): { message: string; code: string; requestId?: string; details?: unknown } {
  const code = (typeof data?.code === "string" && data.code) || `http_${status}`;
  const requestId = typeof data?.request_id === "string" ? data.request_id : undefined;
  const details = data?.details ?? data?.detail;

  let msg = typeof data?.message === "string" && data.message ? data.message : "";
  if (Array.isArray(details) && details.length > 0) {
    const formatted = details
      .map((item) => {
        if (item && typeof item === "object") {
          const rec = item as Record<string, unknown>;
          const loc = Array.isArray(rec.loc)
            ? rec.loc.filter((seg) => seg !== "body").join(".")
            : "";
          const detailMsg = typeof rec.msg === "string" ? rec.msg : JSON.stringify(rec);
          return loc ? `${loc}: ${detailMsg}` : detailMsg;
        }
        return String(item);
      })
      .filter(Boolean);
    if (formatted.length > 0) {
      msg = msg ? `${msg} (${formatted.join("; ")})` : formatted.join("; ");
    }
  } else if (typeof data?.detail === "string" && data.detail && !msg) {
    msg = data.detail;
  }

  return {
    message: msg || `Backend request failed (${status})`,
    code,
    requestId,
    details,
  };
}

export async function apiFetch<T>(
  path: string,
  options: {
    method?: string;
    token?: string | null;
    body?: unknown;
    onUnauthorized?: () => void;
  } = {},
): Promise<T> {
  const isFormData =
    typeof FormData !== "undefined" && options.body instanceof FormData;
  const headers: Record<string, string> = {};
  if (!isFormData) {
    headers["Content-Type"] = "application/json";
  }
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }

  const serializedBody: BodyInit | undefined =
    options.body === undefined
      ? undefined
      : isFormData
        ? (options.body as FormData)
        : typeof options.body === "string"
          ? options.body
          : JSON.stringify(options.body);

  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: options.method || "GET",
    headers,
    body: serializedBody,
    cache: "no-store",
  });

  if (response.status === 204) {
    return undefined as T;
  }

  let data: Record<string, unknown> | null = null;
  try {
    data = (await response.json()) as Record<string, unknown>;
  } catch {
    data = null;
  }

  if (!response.ok) {
    if (response.status === 401 && options.onUnauthorized) {
      options.onUnauthorized();
    }
    const parsed = parseApiErrorPayload(response.status, data);
    throw new ApiError(
      parsed.message,
      response.status,
      parsed.code,
      parsed.requestId,
      parsed.details,
    );
  }

  return data as T;
}

export function tokenResponseToSession(res: AuthTokenResponse): AuthSession {
  return {
    accessToken: res.access_token,
    actorId: res.actor_id,
    role: res.role,
    departmentCode: res.department_code,
    scopes: res.scopes,
    expiresAtMs: Date.now() + res.expires_in * 1000,
  };
}

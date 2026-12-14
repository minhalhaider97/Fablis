let refresh: Promise<boolean> | null = null;

export function csrf() {
  return (
    document.cookie
      .split("; ")
      .find((value) => value.startsWith("dl_csrf="))
      ?.split("=")[1] ?? ""
  );
}

export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const send = () =>
    fetch("/api/v1" + path, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf(),
        ...(method === "POST"
          ? { "Idempotency-Key": crypto.randomUUID() }
          : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  let response = await send();
  if (response.status === 401 && !path.startsWith("/auth/")) {
    refresh ??= fetch("/api/v1/auth/refresh", {
      method: "POST",
      headers: { "X-CSRF-Token": csrf() },
    })
      .then((r) => r.ok)
      .finally(() => {
        refresh = null;
      });
    if (await refresh) response = await send();
    else if (typeof window !== "undefined") {
      window.location.assign(
        "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search),
      );
    }
  }
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    throw new Error(`Server returned an invalid response (HTTP ${response.status}). Please try again.`);
  }
  if (!response.ok) {
    const error = data && typeof data === "object" ? data as Record<string, unknown> : {};
    const message = typeof error.detail === "string" ? error.detail
      : typeof error.title === "string" ? error.title : `Request failed (HTTP ${response.status})`;
    throw new Error(message);
  }
  return data as T;
}

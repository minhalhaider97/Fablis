"use client";

import { useEffect, useState } from "react";

type ConnectionState = "checking" | "connected" | "unavailable";

type PublicConfig = {
  max_target_count: number;
};

export function ApiStatus() {
  const [state, setState] = useState<ConnectionState>("checking");

  useEffect(() => {
    const controller = new AbortController();

    async function checkApi() {
      try {
        const response = await fetch("/api/v1/config", {
          cache: "no-store",
          signal: controller.signal,
        });

        if (!response.ok) {
          throw new Error("API returned a non-success response");
        }

        await (response.json() as Promise<PublicConfig>);
        setState("connected");
      } catch (error) {
        if (!(error instanceof DOMException && error.name === "AbortError")) {
          setState("unavailable");
        }
      }
    }

    void checkApi();
    return () => controller.abort();
  }, []);

  const labels: Record<ConnectionState, string> = {
    checking: "Checking API",
    connected: "API connected",
    unavailable: "API unavailable",
  };

  return (
    <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
      <span
        aria-hidden="true"
        className={[
          "size-2 rounded-full",
          state === "connected"
            ? "bg-[var(--accept)]"
            : state === "unavailable"
              ? "bg-[var(--reject)]"
              : "bg-[var(--review)]",
        ].join(" ")}
      />
      <span aria-live="polite">{labels[state]}</span>
    </div>
  );
}


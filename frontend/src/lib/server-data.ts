import { cookies } from "next/headers";
import { QueryClient } from "@tanstack/react-query";
import type { Workspace } from "@/lib/types";

export async function initialQueries(slug?: string, segments: string[] = []) {
  const queryClient = new QueryClient();
  const cookieHeader = (await cookies()).toString();
  const backend = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";
  async function fetchData(path: string) {
    const response = await fetch(backend + "/api/v1" + path, {
      headers: { Cookie: cookieHeader },
      cache: "no-store",
    });
    if (!response.ok) throw new Error("Initial request unavailable");
    return response.json();
  }
  await queryClient.prefetchQuery({
    queryKey: ["workspaces"],
    queryFn: () => fetchData("/workspaces"),
  });
  const workspaces = queryClient.getQueryData<{ items: Workspace[] }>([
    "workspaces",
  ]);
  const workspace = workspaces?.items.find((w) => w.slug === slug);
  if (workspace) {
    await Promise.all([
      queryClient.prefetchQuery({
        queryKey: ["projects", workspace.id],
        queryFn: () => fetchData("/workspaces/" + workspace.id + "/projects"),
      }),
      queryClient.prefetchQuery({
        queryKey: ["jobs", workspace.id],
        queryFn: () => fetchData("/workspaces/" + workspace.id + "/jobs"),
      }),
      segments[0] === "jobs" && segments[1]
        ? queryClient.prefetchQuery({
            queryKey: ["job", segments[1]],
            queryFn: () => fetchData("/jobs/" + segments[1]),
          })
        : Promise.resolve(),
    ]);
  }
  return queryClient;
}

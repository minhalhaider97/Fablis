import { WorkspaceEntry } from "@/features/workspace/platform";
import { dehydrate, HydrationBoundary } from "@tanstack/react-query";
import { initialQueries } from "@/lib/server-data";

export default async function Page() {
  const client = await initialQueries();
  return <HydrationBoundary state={dehydrate(client)}><WorkspaceEntry /></HydrationBoundary>;
}

import { Platform } from "@/features/workspace/platform";
import { dehydrate, HydrationBoundary } from "@tanstack/react-query";
import { initialQueries } from "@/lib/server-data";
export default async function Page({params}:{params:Promise<{slug:string;segments?:string[]}>}) {
  const {slug,segments}=await params;
  const client = await initialQueries(slug, segments);
  return <HydrationBoundary state={dehydrate(client)}><Platform slug={slug} segments={segments??[]}/></HydrationBoundary>;
}

import { Composer } from "@/features/workspace/workspace";
export default async function Page({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  return <Composer projectId={(await params).id} />;
}

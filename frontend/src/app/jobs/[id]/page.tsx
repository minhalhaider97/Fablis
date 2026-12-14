import { Dataset } from "@/features/workspace/workspace";
export default async function Page({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  return <Dataset jobId={(await params).id} />;
}

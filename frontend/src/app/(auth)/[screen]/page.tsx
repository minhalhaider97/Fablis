import { notFound } from "next/navigation";
import { AuthScreen } from "@/features/auth/auth";

export default async function Page({params,searchParams}:{params:Promise<{screen:string}>;searchParams:Promise<{next?:string}>}) {
  const {screen}=await params;
  const {next}=await searchParams;
  if(!["login","register","forgot","reset","verify-email","invite"].includes(screen)) notFound();
  return <AuthScreen mode={screen} returnTo={typeof next==="string" ? next : "/"}/>;
}

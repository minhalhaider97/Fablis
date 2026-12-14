import type { components } from "@/lib/api/schema";

export type Workspace = components["schemas"]["WorkspaceView"];
export type Project = components["schemas"]["ProjectView"];
export type Asset = components["schemas"]["AssetView"];
export type Range = components["schemas"]["Range"];
export type Plan = components["schemas"]["PlanView"];
export type Job = Required<components["schemas"]["JobView"]>;
export type Output = Required<components["schemas"]["ImageView"]>;
export type Report = components["schemas"]["ReportView"];
export type Export = components["schemas"]["ExportView"];

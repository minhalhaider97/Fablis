import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { api, csrf } from "@/lib/api";

export const typedClient = createClient<paths>({ baseUrl: "" });
typedClient.use({
  onRequest({ request }) {
    request.headers.set("X-CSRF-Token", csrf());
    return request;
  },
  async onResponse({ request, response }) {
    if (response.status === 401 && request.method === "GET") {
      await api("/me");
      return fetch(request.clone());
    }
    return response;
  },
});

export async function getWorkspaces() {
  const { data, response } = await typedClient.GET("/api/v1/workspaces");
  if (!data) throw new Error("Cannot load workspaces (HTTP " + response.status + ")");
  return data;
}

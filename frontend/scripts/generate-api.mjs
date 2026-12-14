import fs from "node:fs";
import openapiTS, { astToString } from "openapi-typescript";

const schema = JSON.parse(fs.readFileSync("src/lib/api/openapi.json", "utf8"));
fs.writeFileSync(
  "src/lib/api/schema.d.ts",
  astToString(await openapiTS(schema)),
);

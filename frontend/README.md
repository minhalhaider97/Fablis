# FABLIS web

Next.js App Router frontend for FABLIS.

~~~powershell
$env:COREPACK_HOME = "../.corepack"
Copy-Item .env.example .env.local
corepack pnpm install
corepack pnpm dev
~~~

In local development, Next.js rewrites /api/v1 requests to BACKEND_URL.


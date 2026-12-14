# FABLIS backend

FastAPI service for the FABLIS dataset workflow.

Dependencies and virtual environments are managed by uv. Run commands from this directory:

~~~powershell
$env:UV_CACHE_DIR = "../.uv-cache"
uv sync --dev
uv run uvicorn app.main:app --reload
~~~

The initial implementation provides:

- GET /healthz
- GET /readyz
- GET /api/v1/config
- OpenAPI 3.1
- The authoritative job-state transition policy

## Cloudflare Workers AI fallback

In `backend/.env`, set `FABLIS_CLOUDFLARE_WORKERS_AI_FREE_ENABLED=true`,
`FABLIS_CLOUDFLARE_ACCOUNT_ID`, and `FABLIS_CLOUDFLARE_API_TOKEN` for a
Cloudflare Workers **Free** account with Workers AI inference permission. Leave
the flag disabled for paid accounts, where usage can incur charges. The token
stays server-side. Rebuild the backend image and recreate the backend, worker,
and beat services to pick up the code and settings.

With no compatible SDXL worker online, create and approve a classification
preview. When configured, FLUX.1 Schnell handles 1024 × 1024
text-to-image previews. FLUX.2 Klein 4B handles the other supported dimensions
and whole-image edit/variation previews with one source image. For edits, the
selected source is sent to Cloudflare as a PNG with each side below 512 pixels.
The backend records the actual generator. Exclusions are included as text
instructions.
The existing local verification and human review apply. Approval pins the selected
provider. Supported classification full runs can also use Cloudflare after a reviewed
preview. Masked/region-specific edits, IP-Adapter and ControlNet retain their compatible
GPU requirements; experimental spatial full runs additionally require quality release.

Copy `.env.example` to `.env` only on first setup. Keep actual keys in that ignored
file; see [configuration and GitHub setup](../docs/github_setup.md). The example uses
Ollama text planning and explicitly disables external/Groq fallback.

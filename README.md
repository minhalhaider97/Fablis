# FABLIS

FABLIS creates, verifies, reviews, and exports image datasets for computer-vision projects.

The repository currently contains:

- backend: a Python 3.12 FastAPI service managed with uv.
- frontend: a Next.js App Router application managed with pnpm through Corepack.
- backend.md, frontend.md, database.md, and architecture.md: the implementation specifications.

## Clone and run on a new computer

The recommended setup runs the application and its infrastructure in Docker, with
Ollama running on the host. No local GPU is required for planning or verification;
photorealistic generation needs configured Cloudflare access or a compatible remote GPU.

### 1. Install prerequisites

- Git.
- Docker Desktop on Windows/macOS, or Docker Engine with Compose v2 on Linux.
  Start Docker before running the commands below. Use Linux containers on Windows.
- Ollama, with enough available memory for the selected models.
- Internet access for container images, dependencies and initial model downloads.

Python, uv, Node and pnpm do not need to be installed on the host for the Docker
application setup. They are needed only for the optional development commands below.
The Dockerfiles supply Python 3.12 and Node 24.

### 2. Clone the repository

Replace `OWNER/REPOSITORY` with the actual GitHub repository path:

```sh
git clone https://github.com/OWNER/REPOSITORY.git fablis
cd fablis
```

### 3. Create private configuration

Windows PowerShell:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
```

Linux/macOS:

```sh
test -f .env || cp .env.example .env
test -f backend/.env || cp backend/.env.example backend/.env
```

Edit these private files before starting:

| File | Values to configure |
|---|---|
| `.env` | Replace `POSTGRES_PASSWORD`, `DATABASE_APP_PASSWORD`, and `MINIO_ROOT_PASSWORD` with separate random URL-safe passwords. Keep the example database/user names unless intentionally changing them. |
| `backend/.env` | Replace `FABLIS_JWT_SECRET` with a random secret of at least 32 characters. Configure the image provider in step 5. |

Use a password manager to generate the secrets. If Python is already installed, this
prints a URL-safe random value; run it separately for each secret:

```sh
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Do not commit these private files. Compose reads database/storage credentials from
the root `.env` and supplies the corresponding internal endpoints to the containers.
`frontend/.env.local` is unnecessary for Docker; Compose configures its backend proxy.

### 4. Set up local planning

Start Ollama, then install the existing text model:

```sh
ollama pull qwen2.5:3b
ollama list
```

If the Ollama desktop application already serves the API, leave it running. Otherwise
run `ollama serve` in a separate terminal. The backend example already contains:

```dotenv
FABLIS_OLLAMA_PLANNING_ENABLED=true
FABLIS_OLLAMA_BASE_URL=http://host.docker.internal:11434
FABLIS_OLLAMA_MODEL=qwen2.5:3b
FABLIS_EXTERNAL_INFERENCE_ENABLED=false
```

Containers must be able to reach the host Ollama API. On Linux, if Ollama is bound
only to loopback, configure its service to listen on a Docker-reachable host interface
using `OLLAMA_HOST`, then restart Ollama. Keep access restricted to the trusted local
host/Docker network. Do not expose an unauthenticated Ollama API publicly.

**Optional visual understanding and verification:**

```sh
ollama pull qwen2.5vl:3b
```

Set `FABLIS_VLM_ENABLED=true` in `backend/.env`. Keep
`FABLIS_VLM_BASE_URL=http://host.docker.internal:11434` and
`FABLIS_VLM_MODEL=qwen2.5vl:3b`. Obtain the installed model digest from
`http://localhost:11434/api/tags` and put it in `FABLIS_VLM_MODEL_REVISION`.
CPU vision inference can take minutes. If evidence is unavailable or uncertain,
applicable explicit human-review gates remain; unavailable mandatory checks do not pass.

### 5. Choose an image-generation provider

For **Cloudflare without a local GPU**, edit `backend/.env`:

```dotenv
FABLIS_CLOUDFLARE_WORKERS_AI_FREE_ENABLED=true
FABLIS_GENERATION_PROVIDER=auto
FABLIS_CLOUDFLARE_ACCOUNT_ID=YOUR_ACCOUNT_ID
FABLIS_CLOUDFLARE_API_TOKEN=YOUR_WORKERS_AI_TOKEN
FABLIS_CLOUDFLARE_MODEL_ID_SCHNELL=@cf/black-forest-labs/flux-1-schnell
FABLIS_CLOUDFLARE_MODEL_ID_KLEIN=@cf/black-forest-labs/flux-2-klein-4b
```

Use your own Workers Free account and an API token authorized for Workers AI inference.
Account/model availability and provider quotas apply. Schnell supports text-to-image;
Klein supports the configured whole-source editing operations. Text-based reference
transfer is approximate, not exact source/identity preservation.

For a **remote GPU**, follow [the Kaggle worker guide](docs/kaggle.md). The optional
GPU path also needs `FABLIS_GPU_ENABLED=true` in the root `.env`. The optional
Docker GPU profile starts with `docker compose --profile gpu up -d`; it starts relay/
tunnel infrastructure, not a remote notebook or a GPU. A separately connected compatible
worker is still required. Never put enrollment credentials in a public notebook/repository.

You can start the website without either provider, but that alone does not enable
photorealistic image generation. Deterministic/procedural workflows have different capabilities.

### 6. Start the application

From the repository root:

```sh
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Database migrations run automatically before the backend starts. Initial verifier model
downloads and image builds can take time; wait for the health checks. Downloads are
cached in Docker volumes for subsequent starts.

| Service | Local address |
|---|---|
| Frontend | http://localhost:3000 |
| API documentation | http://localhost:8000/docs |
| Backend readiness | http://localhost:8000/readyz |
| Development email inbox | http://localhost:8025 |
| MinIO console | http://localhost:9001 |

Sign in to MinIO with the root `.env` values if you need its console. Published service
ports are bound to localhost; this Compose setup is for local development.

### 7. Create your account and first dataset

1. Open the frontend and choose **Create account**. There is no shared default login.
2. Open the development email inbox, find the verification email, and follow its link.
   Local development mail is captured there; it is not delivered to your real email inbox.
3. Sign in, create a workspace/project, and describe a dataset. Start with a small count.
4. Add references if needed, create the plan, and review its limitations and estimates.
5. Approve preview generation, inspect the images, and correct/review annotations as needed.
6. Approve the full run when eligible, review final candidates, then create an export.

Classification ImageFolder exports contain eligible accepted final images. Experimental
detection/segmentation full runs and spatial exports retain independent quality-release
requirements. Cloning source code does not copy another installation's accounts, data,
provider tokens, model cache or quality releases.

### Stop, restart and update

```sh
# Stop the complete project, including optional profile services; keep its data:
docker compose --profile '*' down

# Start it again after Docker and Ollama are running:
docker compose up -d

# Update source and rebuild, preserving private configuration and volumes:
git pull --ff-only
docker compose up --build -d
```

Ollama runs outside Docker: exit its desktop app or stop its host service separately.
Avoid `docker compose down -v` unless you intend to delete persistent project data.
Changing passwords in dotenv alone does not update credentials inside existing volumes.

### Troubleshooting

```sh
docker compose ps
docker compose logs --tail=100 backend worker migrate
docker compose logs --tail=100 verifier
docker compose logs --tail=100 frontend
```

- **Missing Compose password:** fill in the required root `.env` values before starting.
- **Ollama connection refused:** confirm it is running, the required model is installed,
  and Docker can reach its host endpoint. `localhost` inside a container is that container.
- **No compatible generation provider:** configure Cloudflare credentials/flags or connect
  the required GPU worker. Specialized GPU operations cannot be supplied by ordinary t2i.
- **Verifier starting slowly:** inspect its logs for model download/network failures.
- **Email verification/reset:** open the local development inbox at port 8025.
- **Existing-volume authentication failure:** restore the original matching credentials;
  do not delete volumes just to work around a configuration mismatch.
- **Port already in use:** stop the conflicting service or adjust both the port mapping
  and matching URLs/origins. Do not leave frontend/backend/storage origins inconsistent.

Logs/config output may contain private URLs or user data; redact them before sharing.

## Local MVP

The Docker stack includes PostgreSQL, Redis, MinIO, Mailpit, FastAPI, Celery, and
Next.js. Email verification, login, workspace roles and tenant isolation protect
projects and datasets. Verification messages are available at http://localhost:8025.

Upload references, describe a dataset, and review a versioned plan produced by local
Ollama text planning (`qwen2.5:3b`). The example configuration disables external/Groq
fallback. Optional local `qwen2.5vl:3b` handles reference understanding and independent
visual verification when explicitly enabled in `backend/.env`.
Explicit counts, label type, quality and structured revisions are validated by the
backend. Plans expose feasibility, cost ranges, risks and blocking questions.

CPU procedural generation supports classification workflows. A development Kaggle
pull worker now supports SDXL text-to-image generation through expiring credentials,
signed requests, renewable PostgreSQL leases, and a durable completion outbox.
See [Kaggle setup](docs/kaggle.md). Configured Cloudflare FLUX models provide supported
generation without a local GPU. CLIP/DINOv2 and deterministic checks provide supporting
evidence; uncertain visual/label evidence requires explicit human review.

Alembic applies the `datalift` schema with RLS using a separate migration credential.
The API runs under `datalift_app`. PostgreSQL, Redis and object storage use persistent
volumes. Existing legacy tables in `public` are preserved.

Planning now persists structured reference evidence and visual requirements,
validates model capabilities, compiles model-specific prompts, and uses bounded
feedback rather than reporting adapter availability as a success probability.
The separate CPU verifier runs real DINOv2 and CLIP models. The v2 notebook adds
reference-conditioned img2img and explicit-mask inpainting; it must be activated
manually and is not silently substituted for a running text-only worker.
See [the audit](PLANNING_AUDIT.md) and [the redesign](architecture.md#97-planning-intelligence-and-independent-quality-control).

Detection and segmentation previews use configured localization models. Experimental
spatial full runs require an independent quality release. GPU-only operations require
a compatible online worker. These implementations are not a universal quality or
capacity guarantee; the 50,000-image validation limit is not verified execution capacity.

## Configuration and GitHub

Follow [the repository setup guide](docs/github_setup.md) before the first start or push.
Only `.env.example` templates are public. Actual `.env` files, provider tokens, local
datasets, notebooks, logs and account-specific testing reports stay on your machine.

| File | Purpose |
|---|---|
| `.env` | Compose database/storage credentials and optional service flags |
| `backend/.env` | Ollama/VLM settings, Cloudflare tokens and backend application secrets |
| `frontend/.env.local` | Server-side backend proxy address; never provider credentials |

Use different random secrets for a new installation. Existing development defaults in
the code/tests are public examples, not production secrets. Keep the credentials for
existing database/object-storage volumes unless performing an intentional migration.

## Start the backend

Optional host development requires Python 3.12 and uv. Frontend host development
requires Node 24 and Corepack/pnpm; the pinned pnpm version is in `frontend/package.json`.

Manual development requires PostgreSQL reachable at FABLIS_DATABASE_URL.
For the configured database and storage, use the Docker quick start above. Host-only
development also needs localhost Redis, S3/MinIO and verifier settings, matching database
credentials and separately running Celery workers. Avoid binding a host dev server to
the same port as an already running Docker frontend/backend.

~~~powershell
cd backend
$env:UV_CACHE_DIR = "../.uv-cache"
uv sync --dev
uv run uvicorn app.main:app --reload
~~~

The API is available at http://127.0.0.1:8000. OpenAPI is at http://127.0.0.1:8000/docs.

## Start the frontend

~~~powershell
cd frontend
$env:COREPACK_HOME = "../.corepack"
if (!(Test-Path .env.local)) { Copy-Item .env.example .env.local }
corepack pnpm install
corepack pnpm dev
~~~

The web application is available at http://localhost:3000. In development, Next.js proxies /api/v1 to BACKEND_URL.

## Run initial checks

~~~powershell
cd backend
$env:UV_CACHE_DIR = "../.uv-cache"
uv run python -m pytest
uv run python -m ruff check .

cd ../frontend
$env:COREPACK_HOME = "../.corepack"
corepack pnpm typecheck
corepack pnpm lint
corepack pnpm build
~~~

Run the complete browser workflow against the Docker stack with corepack pnpm test:e2e
from frontend. The Windows configuration uses the installed Edge browser.
The API integration tests run with `FABLIS_TEST_URL=http://localhost:8000/api/v1`.
GPU transport integration checks use `FABLIS_DATABASE_TESTS=1` and local PostgreSQL
and MinIO; they use deterministic images and consume no Groq or GPU quota.

Keep provider credentials in `backend/.env`. The optional Kaggle CLI reads
`KAGGLE_API_TOKEN` from the root `.env`; that key is never sent to a notebook.
Local handoffs and account-specific audit reports are intentionally excluded from Git.

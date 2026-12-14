# Repository configuration and publishing

Public files contain source, migrations, lockfiles, general specifications and safe
configuration templates. Private files retain credentials and local account/runtime
information. Do not copy values from private files into issues, commits or screenshots.

## First installation

Requirements: Git, Docker Compose v2, Python 3.12/uv for backend development, and
Node/Corepack/pnpm for frontend development. Docker builds use the existing lockfiles.

From the project root, copy these templates **only when the destination does not exist**:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
if (!(Test-Path frontend/.env.local)) { Copy-Item frontend/.env.example frontend/.env.local }
```

Edit the private files before starting:

- Root `.env`: `POSTGRES_PASSWORD`, `DATABASE_APP_PASSWORD`, `MINIO_ROOT_PASSWORD`.
  For a new installation generate separate random URL-safe passwords; database
  passwords are interpolated into connection URLs. Do not include `$`, URL delimiters
  or whitespace without implementing the corresponding escaping.
- `backend/.env`: set a random `FABLIS_JWT_SECRET` for a new installation, configure
  Ollama endpoints and optionally Cloudflare credentials. Cloudflare examples leave
  tokens/account IDs empty and hosted generation disabled until configured.
- `frontend/.env.local`: `BACKEND_URL` is server-only. Provider keys must never be
  placed here, in browser source, or in any `NEXT_PUBLIC_*` variable.

A random value can be generated locally without installing another package:

```powershell
uv run --project backend python -c "import secrets; print(secrets.token_urlsafe(32))"
```

The Compose stack injects its database/Redis/MinIO endpoints into backend, worker and
beat. Root Compose passwords override corresponding backend dotenv values for these
containers. For host-only backend development set the same credentials with localhost
endpoints in `backend/.env`; migrations also use `DATABASE_ADMIN_URL` and
`DATABASE_APP_PASSWORD` from the process environment.

Ollama text planning uses `qwen2.5:3b`. If required, explicitly install/enable the existing
vision model `qwen2.5vl:3b`; configure its installed digest in
`FABLIS_VLM_MODEL_REVISION`. Docker uses `host.docker.internal:11434`; a backend running
directly on the host normally uses `localhost:11434`. No Groq fallback is enabled by
the examples. Cloudflare and GPU configuration remain optional and separate.

```powershell
docker compose config --quiet
docker compose up --build -d
```

Frontend: http://localhost:3000. API: http://localhost:8000/docs.
Development email inbox: http://localhost:8025.

## Existing installations

Do not replace private `.env` files with the examples. Existing database/object-storage
volumes keep their original users/passwords. Changing only dotenv does not migrate
those credentials. The GitHub preparation retained current effective credentials and
did not restart services, rotate secrets, reset volumes or remove user datasets.

Development credential defaults in existing code/test fixtures are deliberately public
compatibility examples. They must not be used for an internet-facing deployment.

## Private versus public

| Keep private (ignored) | Safe to commit |
|---|---|
| Root/backend `.env`, `.env.production`, frontend `.env.local` | `.env.example` templates with blank tokens/placeholders |
| `.local/` notebooks, worker enrollment codes, tunnels and session cookies | Worker source and generic setup documentation |
| Cloudflare/Kaggle/Groq credentials, private keys | Environment variable names and model IDs |
| Local reports containing personal paths, account/workspace/job IDs | General architecture/specifications |
| Generated datasets, database dumps, model weights, logs and caches | Migrations, source tests and dependency lockfiles |

Ignored reports remain in their original local locations so existing notes and IDE tabs
continue working. The exact report paths are listed in `.gitignore`. Do not use
`git add --force` for these files. Back up private configuration independently of GitHub;
Docker volumes and uploaded/generated images are not stored by a source-code push.

## Before pushing

```powershell
git status --short
git check-ignore .env backend/.env frontend/.env.local .local/live-e2e/auth.json
git add .
git diff --cached --stat
git diff --cached --name-only
```

Inspect staged files for credentials and account-specific data. Real `.env` files should
be ignored; `.env.example` files should remain publishable. Use GitHub secret scanning
and push protection when available. `.gitignore` does not remove a secret from existing
Git history: if a real secret was already published elsewhere, revoke/rotate it with
the provider and clean that history separately.

Once the destination repository is known and Git author identity is configured:

```powershell
git commit -m "Initial FABLIS source"
git remote add origin https://github.com/OWNER/REPOSITORY.git
git push -u origin main
```

Use credential-manager/SSH authentication; never embed an access token in the remote
URL. This repository does not set or invent a public Git author identity or project license.

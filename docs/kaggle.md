# Kaggle development worker

December4: import the refreshed `.local/kaggle/worker.ipynb` into the stopped editor.
Add/enable Kaggle Secret **FABLIS_GPU_ENROLLMENT_CODE** using the value in
`.local/kaggle-enrollment.txt`, then Run All. This is not the Kaggle account API token.
The enrollment expires after30minutes and is single use. Setup supplies the GPU API
URL and actual worker-source hash. Local app, CPU models and existing tunnel returned
HTTP200 at deployment. No GPU generation was tested during this implementation pass.

Optional Grounding DINO/SAM/OWLv2 and IP-Adapter/ControlNet integrations now exist,
with live quality validation pending and risky flags off. Current capability/validation
inventory is in `implementation_status.md`; limitations further below are historical.

The API, planner, database, storage, review UI and exports run on your CPU machine.
The notebook runs SDXL text-to-image inference. The initial model is
`stabilityai/stable-diffusion-xl-base-1.0`; its loading/inference code follows the
[Diffusers SDXL documentation](https://huggingface.co/docs/diffusers/main/en/using-diffusers/sdxl).
The v2 notebook additionally supports image-to-image and explicit-mask inpainting.
Its claim manifest advertises supported operations; the old worker remains supported
as text-to-image only. DINOv2/CLIP run in the separate CPU verifier service. Detection,
automatic segmentation and calibrated quality thresholds remain pending.

## Credentials and startup

Keep `GROQ_API_KEY` in `backend/.env`. Keep `KAGGLE_API_TOKEN` in the root `.env`.
Set `FABLIS_GPU_ENABLED=true` in the root `.env` for Docker Compose. Neither file
is included in application images. Kaggle account credentials remain on this PC.

```powershell
docker compose build backend frontend
docker compose --profile gpu up -d backend frontend worker beat gpu-relay
```

Start the independent CPU models with `docker compose up -d verifier`. Model weights
are cached in the verifier-models volume. New intelligent plans require actual
verifier readiness; warnings for insufficient reference samples do not mean DINO is
unconfigured. Neither DINO similarity nor a safe image proves a required attribute
exists; semantic criteria and CLIP comparisons are separate evidence.

The updated local `.local/kaggle/worker.ipynb` contains v2 code, without credentials.
Import it manually when you intend to replace the stopped/older session. Existing
worker credentials and the tunnel are not changed by backend deployment. A consumed
enrollment code cannot be reused after restarting; generate a fresh one when needed.

The `gpu-relay` listens on localhost:8081. It forwards only signed worker control
requests, one-use enrollment, and presigned GPU output uploads. It does not expose
the app, authentication, database, MinIO management or object listing. PostgreSQL
and MinIO ports remain bound to localhost.

For a temporary HTTPS address, use the official Cloudflare client:

```powershell
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8081 --protocol http2
```

An optional `gpu-tunnel` Compose service runs the same client inside Docker. On this
machine its outbound connection timed out, so the verified Windows binary in
`.local/cloudflared.exe` was used. Its background process ID is in `.local/tunnel.pid`,
and logs are in `.local/tunnel.log`. No visible terminal window is required.
Quick Tunnel hostnames change after a restart; see
[Cloudflare's development tunnel documentation](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

From the repository root, replace `HOSTNAME` with the HTTPS hostname from the log:

```powershell
uv run --project backend --with kaggle python backend/scripts/kaggle_session.py check
uv run --project backend --with kaggle python backend/scripts/kaggle_session.py prepare --tunnel https://HOSTNAME.trycloudflare.com
uv run --project backend --with kaggle python backend/scripts/kaggle_session.py save
uv run --project backend --with kaggle python backend/scripts/kaggle_session.py status
```

`prepare` creates a dedicated local development account/workspace on first use.
Its login is stored in ignored `.local/gpu-session.json`. Later calls reuse it,
revoke its previous worker and create a fresh two-hour identity. The generated
notebook reads a single-use enrollment code from Kaggle Secrets. Copy the value from
ignored `.local/kaggle-enrollment.txt` into a Secret named `FABLIS_GPU_ENROLLMENT_CODE`
and enable it for the notebook. The code is valid for 30 minutes and is exchanged
for a worker token held only in process memory. No credential is embedded in the
updated notebook source. `save` updates the notebook without starting it; refresh the
editor and use Run All yourself. The optional `push` command launches a background
run capped at one hour. The account needs an available GPU entitlement and quota.

The script saves `OWNER/fablis-development-worker` privately using the official
[Kaggle push API](https://github.com/Kaggle/kaggle-cli/blob/main/docs/kernels.md).
A submitted or queued notebook is not yet a connected GPU. Wait for a recent
heartbeat in **Settings → gpu workers**; model downloading/warmup happens first.

For an existing app workspace, create worker credentials in that workspace's GPU
settings and run `backend/gpu_worker.py` with `FABLIS_GPU_API_URL` and
`FABLIS_GPU_WORKER_TOKEN` supplied through Kaggle Secrets. Secrets must be added and
attached in the notebook editor; the official CLI has no secret creation support.

## Execution and recovery

The planner marks `diffusers_t2i` available only while a compatible worker has a
recent heartbeat. Approval also checks availability and workspace adapter settings.
Only classification jobs currently pass the independent-labeler availability gate.

Execution persists a deterministic candidate task, commits it and releases its CPU
worker. The notebook polls with timestamped HMAC signatures and unique nonces.
PostgreSQL `SKIP LOCKED` claims prevent duplicate assignment. A heartbeat renews
the three-minute lease; expired leases can be reclaimed up to three attempts.
Late results and results from canceled or superseded plans are rejected.

Each lease gets its own presigned PNG upload key. Tunneled uploads additionally
require a proof checked against the active lease, worker and job; development storage
credentials alone do not authorize relay uploads. Completion validates size, format
and decoding, freezes the result under a server-owned key, and queues a durable
resume task in the same transaction. The existing deterministic image ID and job
lock prevent repeated callbacks from duplicating images or credit debits.

The initial worker processes one candidate at a time and uses one CUDA device with
CPU offload; it does not combine both T4 cards into a single GPU or promise parallel
throughput. Output classification/safety still uses Groq, and missing embedding
verification routes outputs to review. No automatic acceptance scores are invented.

## Stop and reconnect

Stop the notebook from its Kaggle page and revoke its identity in workspace GPU
settings. Stop the host tunnel using the recorded process ID after checking it is
still the `cloudflared` process. The Docker relay can be stopped with:

```powershell
docker compose --profile gpu stop gpu-relay gpu-tunnel
```

After restarting a tunnel or an expired notebook, run `prepare` with the new hostname
and then `save`. Replace the Kaggle Secret with the newly generated value and Run All.
A code already redeemed by a prior notebook cannot enroll again. Stop any older
queued background version in Kaggle first. The supported cancellation API needs a
session ID which the notebook status API does not return; the launcher does not
guess session IDs or delete notebooks to cancel a run.
Development worker endpoints are disabled outside development/test environments.
This integration is for the project's permitted development workloads; it is not
the commercial serving backend described in `architecture.md`.

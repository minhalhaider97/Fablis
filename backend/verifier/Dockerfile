FROM ghcr.io/astral-sh/uv:0.13.0-python3.12-trixie-slim
WORKDIR /verifier
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY server.py ./
COPY localization.py ./
ENV HF_HOME=/models HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false
CMD ["uv", "run", "--no-sync", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8010", "--no-access-log"]

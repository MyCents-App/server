# MyCents backend — the image Render builds (render.yaml, docs/deploy_render.md).
#
# Only app/ ships: the server reads nothing else at runtime. Settings come
# from environment variables, not .env, which stays out of the image
# (.dockerignore) along with secrets/.
#
#     docker build -t mycents-api .
#     docker run --rm -p 8080:8080 --env-file .env \
#         -v "$PWD/secrets:/etc/secrets:ro" \
#         -e GOOGLE_APPLICATION_CREDENTIALS=/etc/secrets/firebase-service-account.json \
#         mycents-api

FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.10 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/srv/.venv/bin:$PATH"

WORKDIR /srv

# Dependencies first, so a code-only change reuses this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY start.sh ./

# Stays root: Render's secret files under /etc/secrets are not guaranteed
# readable by another user (render.com/docs/docker-secrets).

CMD ["sh", "start.sh"]

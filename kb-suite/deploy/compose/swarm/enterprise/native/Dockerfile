ARG PYTHON_IMAGE=python:3.11-slim-bookworm
ARG NODE_IMAGE=node:22-slim
ARG NGINX_IMAGE=nginx:alpine
FROM ${PYTHON_IMAGE} AS source
WORKDIR /opt/baseline
COPY pinned_sources.py .
COPY patches /opt/baseline/patches
COPY dependencies /opt/baseline/dependencies
RUN --mount=type=bind,from=enterprise-sources,target=/archives python pinned_sources.py

FROM ${PYTHON_IMAGE} AS python-base
ENV UV_SYSTEM_PYTHON=true UV_HTTP_TIMEOUT=120 PYTHONUNBUFFERED=1
RUN --mount=type=cache,target=/root/.cache/pip python -m pip install uv==0.12.24

FROM python-base AS management
COPY --from=source /pinned/control-plane /src/agent-runtime
WORKDIR /src/agent-runtime
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --system -e foundation -e service \
    -e applications/manager/identity_center -e applications/manager/manager_server

FROM ${NODE_IMAGE} AS manager-build
ENV NODE_OPTIONS=--max-old-space-size=3072
WORKDIR /src/control-plane
COPY --from=source /pinned/control-plane/applications/manager/manager_web/ applications/manager/manager_web/
COPY --from=source /pinned/control-plane/docker/jiuwenswarm-ee/manager-web.nginx.conf.template docker/jiuwenswarm-ee/
COPY patches/manager-web/0003-manager-web-private-skillhub.patch /tmp/market.patch
RUN apt-get update && apt-get install -y --no-install-recommends git && git apply --whitespace=error-all /tmp/market.patch
WORKDIR /src/control-plane/applications/manager/manager_web
RUN --mount=type=cache,target=/root/.npm npm ci && npm run build

FROM ${NGINX_IMAGE} AS manager-web
COPY --from=manager-build /src/control-plane/applications/manager/manager_web/dist /app/agent-runtime/applications/manager/manager_web/dist
COPY --from=manager-build /src/control-plane/docker/jiuwenswarm-ee/manager-web.nginx.conf.template /etc/nginx/templates/default.conf.template

FROM ${NGINX_IMAGE} AS user-web-base
COPY --from=source /pinned/jiuwenswarm/docker/jiuwenswarm-ee/web.nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=source /pinned/jiuwenswarm/docker/jiuwenswarm-ee/web-optional-upstreams.sh /docker-entrypoint.d/15-optional-upstreams.sh
RUN chmod +x /docker-entrypoint.d/15-optional-upstreams.sh && mkdir -p /etc/nginx/optional-upstreams

FROM python-base AS execution-base
WORKDIR /src/jiuwenswarm
COPY --from=source /pinned/jiuwenswarm/pyproject.toml /pinned/jiuwenswarm/uv.lock ./
# Use the frozen third-party lock; the seven project sources come from BASE, not Git URLs in the lock.
RUN --mount=type=cache,target=/root/.cache/uv uv export --frozen --offline --no-hashes --no-dev --no-emit-project \
    --no-emit-package agent-gateway --no-emit-package jiuwenmemory --no-emit-package openjiuwen \
    --no-emit-package openjiuwen-computeruse --no-emit-package openjiuwen-e2a \
    --no-emit-package openjiuwen-runtime-foundation -o /tmp/runtime.txt >/dev/null && \
    uv pip install --system --no-deps -r /tmp/runtime.txt && \
    uv pip install --system --no-deps aio-pika kubernetes-asyncio==35.0.0 kubernetes==35.0.0 ruff==0.9.10 && \
    uv pip install --system aiormq pamqp six
COPY --from=source /pinned/agent-core /src/agent-core
COPY --from=source /pinned/agent-gateway /src/agent-gateway
COPY --from=source /pinned/agent-protocol/e2a-python-sdk /src/agent-protocol/openjiuwen-e2a
COPY --from=source /pinned/agent-memory /src/agent-memory
COPY --from=source /pinned/computer-use /src/computer-use
COPY --from=source /pinned/agent-runtime/foundation /src/agent-runtime/foundation
COPY --from=source /pinned/agent-runtime/management /src/agent-runtime/management
COPY --from=source /pinned/jiuwenswarm /src/jiuwenswarm
# Swarm's lock already supplies setuptools, packaging, Pillow and regex. Do not fetch
# a separate build environment for each editable project (including computer-use).
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --system --no-deps wheel==0.48.0
RUN --network=none python -m pip install --no-index --no-build-isolation --no-deps \
    -e /src/agent-core -e /src/agent-gateway -e /src/agent-protocol/openjiuwen-e2a -e /src/agent-memory \
    -e /src/computer-use -e /src/agent-runtime/foundation -e /src/agent-runtime/management -e /src/jiuwenswarm
RUN useradd -m -u 1000 app && install -d -o app -g app /home/app/.jiuwenswarm /var/lib/workswarm-trust
ENV HOME=/home/app
USER app

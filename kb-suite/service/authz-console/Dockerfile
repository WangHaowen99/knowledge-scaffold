FROM node:22-slim AS frontend-build
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci --prefer-offline --registry=https://registry.npmmirror.com
COPY frontend/ ./
RUN npm run build

FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CONSOLE_STATIC_DIR=/opt/authz-console/static

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" \
      "pydantic>=2.6,<3" "pydantic-settings>=2.2,<3" "pyyaml>=6,<7"

COPY pyproject.toml ./
COPY authz_console ./authz_console
RUN pip install --no-cache-dir --no-deps .
COPY --from=frontend-build /build/dist /opt/authz-console/static

RUN useradd -r -u 10001 console
USER console

EXPOSE 8080
CMD ["uvicorn", "authz_console.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]

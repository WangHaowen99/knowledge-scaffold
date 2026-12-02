FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" "pydantic>=2.6,<3" "cryptography>=42"

# Build with: docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/consumer-adapter
COPY --from=onto-kit pyproject.toml /opt/src/onto-kit/pyproject.toml
COPY --from=onto-kit onto_kit /opt/src/onto-kit/onto_kit
RUN pip install --no-cache-dir --no-deps /opt/src/onto-kit && rm -rf /opt/src

COPY pyproject.toml ./
COPY consumer_adapter ./consumer_adapter
RUN pip install --no-cache-dir --no-deps .

# SQLite state (sessions, workspaces, idempotent replies) and the cached package zips; compose mounts a volume here
RUN useradd -r -u 10001 consumeradapter && mkdir -p /data && chown consumeradapter /data
USER consumeradapter
VOLUME /data

EXPOSE 8080
CMD ["uvicorn", "consumer_adapter.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

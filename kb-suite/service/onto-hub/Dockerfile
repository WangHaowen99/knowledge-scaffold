FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" "pydantic>=2.6,<3" \
      "pydantic-settings>=2.2,<3" "python-multipart>=0.0.9" "pyyaml>=6,<7" "cryptography>=42"

# Build with: docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/onto-hub
COPY --from=onto-kit . /opt/src/onto-kit
RUN pip install --no-cache-dir --no-deps /opt/src/onto-kit && rm -rf /opt/src

COPY pyproject.toml ./
COPY onto_hub ./onto_hub
RUN pip install --no-cache-dir --no-deps .

# SQLite database and package files (packages/<pid>/<ver>.zip); compose mounts a volume here
RUN useradd -r -u 10001 ontohub && mkdir -p /data && chown ontohub /data
USER ontohub
VOLUME /data

EXPOSE 8080
CMD ["uvicorn", "onto_hub.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

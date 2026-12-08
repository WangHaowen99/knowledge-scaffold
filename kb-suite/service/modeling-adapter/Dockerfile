FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MODELING_ADAPTER_DATA_DIR=/data

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" "python-multipart>=0.0.9" \
      "cryptography>=42"

# Build with: docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/modeling-adapter
COPY --from=onto-kit . /opt/src/onto-kit
RUN pip install --no-cache-dir --no-deps /opt/src/onto-kit && rm -rf /opt/src

COPY pyproject.toml ./
COPY modeling_adapter ./modeling_adapter
RUN pip install --no-cache-dir --no-deps .

# workspace -> engine project, material sources, run events: compose mounts a volume here
RUN useradd -r -u 10001 adapter && mkdir -p /data && chown adapter /data
USER adapter
VOLUME /data

EXPOSE 8080
CMD ["uvicorn", "modeling_adapter.main:app", "--host", "0.0.0.0", "--port", "8080"]

FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" \
      "pydantic-settings>=2.2,<3" "python-multipart>=0.0.9" "asyncpg>=0.29,<0.31"
ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update -qq \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

# Build with: docker build --build-context provider-kit=<kb-suite>/service/provider-kit \
#   --build-context kb-service=<kb-suite>/service/kb-service <kb-suite>/service/weknora-adapter
# The adapter uses the shared parsing and reading code without kb-service's database or worker dependencies.
COPY --from=provider-kit . /opt/src/provider-kit
COPY --from=kb-service pyproject.toml /opt/src/kb-service/pyproject.toml
COPY --from=kb-service kb_service /opt/src/kb-service/kb_service
RUN pip install --no-cache-dir --no-deps /opt/src/provider-kit /opt/src/kb-service && rm -rf /opt/src

COPY pyproject.toml ./
COPY weknora_adapter ./weknora_adapter
RUN pip install --no-cache-dir --no-deps .

# the MinerU and media settings kb-gateway hands over, and the recordings kept for preview; compose mounts a volume here
RUN mkdir -p /data && chown nobody /data
USER nobody
VOLUME /data
EXPOSE 8080
CMD ["uvicorn", "weknora_adapter.main:app", "--host", "0.0.0.0", "--port", "8080"]

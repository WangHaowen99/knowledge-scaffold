FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "pydantic-settings>=2.2,<3" \
      "python-multipart>=0.0.9" "httpx>=0.27,<1.0" "cryptography>=42"

COPY pyproject.toml ./
COPY kb_auth ./kb_auth
RUN pip install --no-cache-dir --no-deps .

RUN useradd -r -u 10002 kbauth && mkdir -p /data && chown kbauth /data
USER kbauth
# the assertion signing key and the cookie key, created on first start
VOLUME /data

EXPOSE 8080
CMD ["uvicorn", "kb_auth.main:app", "--host", "0.0.0.0", "--port", "8080"]

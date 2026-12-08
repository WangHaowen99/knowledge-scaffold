FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir \
      'fastapi>=0.115,<1.0' 'uvicorn>=0.30,<1.0' 'asyncpg>=0.29,<0.32' \
      'httpx>=0.27,<1.0' 'pydantic-settings>=2.2,<3' 'PyYAML>=6,<7'
COPY authz_service ./authz_service
COPY model/model.fga model/model.json model/roles.yaml ./model/
COPY migrations ./migrations
COPY deploy/sources.yaml ./deploy/
USER 10001
EXPOSE 8080
CMD ["uvicorn", "authz_service.main:app", "--host", "0.0.0.0", "--port", "8080"]

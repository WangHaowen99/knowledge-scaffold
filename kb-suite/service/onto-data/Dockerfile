FROM docker.1ms.run/library/python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
# database drivers ship as wheels (psycopg binary, PyMySQL, pymssql with FreeTDS, neo4j): no system packages
RUN pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" "uvicorn[standard]>=0.30,<1.0" "httpx>=0.27,<1.0" "pydantic>=2.6,<3" \
      "pydantic-settings>=2.2,<3" "cryptography>=42" "sqlalchemy>=2.0,<3" "sqlglot>=25,<31" \
      "psycopg[binary]>=3.1,<4" "pymysql>=1.1,<2" "pymssql>=2.3,<3" "neo4j>=5.20,<6"

# Build with: docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/onto-data
COPY --from=onto-kit pyproject.toml /opt/src/onto-kit/pyproject.toml
COPY --from=onto-kit onto_kit /opt/src/onto-kit/onto_kit
RUN pip install --no-cache-dir --no-deps /opt/src/onto-kit && rm -rf /opt/src

COPY pyproject.toml ./
COPY onto_data ./onto_data
RUN pip install --no-cache-dir --no-deps .

RUN useradd -r -u 10001 ontodata && mkdir -p /data && chown ontodata /data
USER ontodata
# connectors (passwords sealed with ONTODATA_SECRET_KEY), mapping sets, drafts and the query log
VOLUME /data

EXPOSE 8080
CMD ["uvicorn", "onto_data.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]

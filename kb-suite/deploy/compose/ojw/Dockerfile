# OJW-Knora (profile ojw) built from the remote commit exported by kbsuite.sh build-ojw.
# The ojw-src build context contains that commit's pyproject.toml and src/ojw_knora.
ARG PYTHON_IMAGE=docker.1ms.run/library/python:3.12-slim
FROM ${PYTHON_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=ojw-src pyproject.toml /opt/src/ojw-knora/pyproject.toml
COPY --from=ojw-src src /opt/src/ojw-knora/src
RUN pip install --no-cache-dir /opt/src/ojw-knora && rm -rf /opt/src

COPY entrypoint.sh /usr/local/bin/ojw-entrypoint
RUN chmod 755 /usr/local/bin/ojw-entrypoint && mkdir -p /data /token /ojw-settings && chown nobody:nogroup /data /token /ojw-settings

USER nobody
WORKDIR /data
VOLUME ["/data", "/token"]
EXPOSE 8000
ENTRYPOINT ["ojw-entrypoint"]

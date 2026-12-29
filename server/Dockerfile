FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

ARG APT_MIRROR=mirrors.aliyun.com
# Disable HTTP pipelining and allow overriding the mirror for unreliable networks.
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::http::Pipeline-Depth=0 update \
    && apt-get -o Acquire::http::Pipeline-Depth=0 install -y --no-install-recommends \
        ca-certificates ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

ARG INSTALL_QA=false
COPY requirements-qa.txt ./
RUN if [ "$INSTALL_QA" = "true" ]; then \
        pip install --no-cache-dir -r requirements-qa.txt; \
    fi

COPY app ./app
COPY worker ./worker
COPY qa ./qa
COPY tests ./tests

EXPOSE 8000 8001

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "info"]

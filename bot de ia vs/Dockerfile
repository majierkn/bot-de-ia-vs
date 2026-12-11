FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
COPY requirements.txt ./
RUN pip install --upgrade pip \
    && pip install --prefix=/install -r requirements.txt

FROM python:3.12-slim AS runtime

ARG DENO_VERSION=2.9.9
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/usr/local/bin:/usr/bin:/bin"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg unzip \
    && rm -rf /var/lib/apt/lists/* \
    && arch="$(dpkg --print-architecture)" \
    && case "$arch" in amd64) deno_arch=x86_64 ;; arm64) deno_arch=aarch64 ;; *) echo "Arquitetura sem binário Deno: $arch" >&2; exit 1 ;; esac \
    && curl -fsSL "https://dl.deno.land/release/v${DENO_VERSION}/deno-${deno_arch}-unknown-linux-gnu.zip" -o /tmp/deno.zip \
    && unzip /tmp/deno.zip deno -d /usr/local/bin \
    && chmod 0755 /usr/local/bin/deno \
    && rm /tmp/deno.zip \
    && groupadd --gid 10001 ritmo \
    && useradd --uid 10001 --gid ritmo --create-home --shell /usr/sbin/nologin ritmo \
    && mkdir -p /app/data /app/logs \
    && chown -R ritmo:ritmo /app

WORKDIR /app
COPY --from=builder /install /usr/local
COPY --chown=ritmo:ritmo . .
USER ritmo

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os,urllib.request; port=os.getenv('WEB_PORT','8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3) if os.getenv('WEB_ENABLED','false').lower() == 'true' else os.kill(1,0)" || exit 1

CMD ["python", "main.py"]

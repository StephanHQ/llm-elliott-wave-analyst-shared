# ── Build stage ──
FROM python:3.12-slim AS builder

RUN apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends \
        libfreetype6-dev libpng-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Runtime stage ──
FROM python:3.12-slim

RUN apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends \
        libfreetype6 libpng16-16 curl && \
    rm -rf /var/lib/apt/lists/*

# ── Claude CLI (hard runtime dependency) ──
# Every LLM call shells out to `claude -p` (src/engine/cli_client.py:36). There
# is no anthropic SDK in requirements.txt and no API fallback, so without this
# the image builds fine and then dies at the first analysis call with
# FileNotFoundError. Auth is a long-lived OAuth token in CLAUDE_CODE_OAUTH_TOKEN
# (see docs/claude_cli_auth.md) — no interactive login at build or start.
# Node comes from Debian's own repo rather than NodeSource: no third-party
# keyring (which would also need gnupg installed here), no curl|bash, and
# bookworm's nodejs 18 already satisfies claude-code's Node >=18 requirement.
# `claude --version` fails the BUILD if the install silently did not land.
RUN apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends nodejs npm && \
    npm install -g @anthropic-ai/claude-code && \
    npm cache clean --force && \
    rm -rf /var/lib/apt/lists/* && \
    claude --version

RUN groupadd -r trader && useradd -r -g trader -d /app -s /sbin/nologin trader

WORKDIR /app

COPY --from=builder /install /usr/local
COPY --chown=trader:trader . .

RUN mkdir -p /app/_store /app/_cache /app/_history && \
    chown -R trader:trader /app

VOLUME ["/app/_store", "/app/_cache", "/app/_history"]

EXPOSE 8080

USER trader

HEALTHCHECK --interval=2m --timeout=10s --start-period=3m --retries=3 \
    CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://localhost:8080/health'); sys.exit(0 if r.status==200 else 1)"

# Single entry point — "start" subcommand runs the production loop
ENTRYPOINT ["python", "main.py", "start"]
# API, worker, scheduler, watchdog and migrations: one image, different commands.
FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
# Chromium draws the ad images; Noto has the Indian scripts.
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium fonts-noto-core fonts-noto-color-emoji && rm -rf /var/lib/apt/lists/*
# Its own sandbox cannot start inside a container. It opens only pages we wrote, as a plain user.
RUN echo 'export CHROMIUM_FLAGS="$CHROMIUM_FLAGS --no-sandbox --disable-dev-shm-usage"' \
    > /etc/chromium.d/container
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY . .
RUN useradd --create-home app && mkdir /beat && chown app /beat
USER app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    RENDER_BROWSER=/usr/bin/chromium

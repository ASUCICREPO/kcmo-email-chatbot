# ============================================================
# KCMO Web Crawler — Fargate Container Image
# Build context: repo root (set by WebCrawlerConstruct)
# Entry point: python -m worker (backend/worker/__main__.py)
# ============================================================

FROM public.ecr.aws/docker/library/python:3.12-slim

# Install system dependencies for Playwright (browser mode)
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    gnupg \
    ca-certificates \
    fonts-liberation \
    libasound2 \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libcups2 \
    libdbus-1-3 \
    libdrm2 \
    libgbm1 \
    libgtk-3-0 \
    libnspr4 \
    libnss3 \
    libx11-xcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxrandr2 \
    libxss1 \
    libxtst6 \
    xdg-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy and install Python dependencies
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Install Chromium system dependencies as root (requires apt-get)
# NOTE: All system deps are already installed explicitly above via apt-get.
# playwright install-deps is intentionally omitted to avoid redundant apt-get
# calls during Docker build which can fail due to network/package resolution.

# Copy worker source
COPY backend/worker ./worker

# Create non-root user and install Chromium binary as that user so it
# lands in /home/crawler/.cache — not /root/.cache which is inaccessible
# at runtime. --with-deps is split: deps above (root), binary here (user).
# ADR: Split playwright install | Rationale: --with-deps needs apt (root),
#      but the browser binary must be in the runtime user's home dir.
#      Alternative: PLAYWRIGHT_BROWSERS_PATH=/ms-playwright shared dir
#      (rejected — requires chown dance, this is cleaner for a PoC)
RUN useradd -m -u 1000 crawler
USER crawler
RUN playwright install chromium

# Entry point: python -m worker (calls worker/__main__.py → main())
ENTRYPOINT ["python", "-m", "worker"]

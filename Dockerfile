# A Dockerfile is the recipe for an image: a package with the program and
# everything it needs to run. This recipe has two parts. The first installs the
# dependencies; the second keeps only the result.

# --- Part 1: install ---
FROM python:3.13-slim AS build

# uv installs the Python dependencies at the exact versions in uv.lock.
RUN pip install --no-cache-dir uv==0.14.0
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, then the code. Docker caches each step, so when only the
# code changes it doesn't reinstall everything.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- Part 2: the final image ---
FROM python:3.13-slim

# Lumi runs as a user without administrator rights.
RUN useradd --uid 10001 --no-create-home lumi \
    && install --directory --owner=lumi --group=lumi /data

COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LUMI_DATA_DIR=/data

USER lumi
EXPOSE 8000

# Docker asks this every 30 seconds to find out whether Lumi is healthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

CMD ["uvicorn", "lumi.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

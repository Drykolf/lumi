# Un Dockerfile es la receta de una imagen: un paquete con el programa y todo
# lo que necesita para correr. Esta receta tiene dos partes. La primera instala
# las dependencias; la segunda se queda solo con el resultado.

# --- Parte 1: instalar ---
FROM python:3.13-slim AS build

# uv instala las dependencias de Python con las versiones exactas de uv.lock.
RUN pip install --no-cache-dir uv==0.14.0
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Primero las dependencias y después el código. Docker guarda cada paso, así que
# si solo cambia el código no vuelve a instalar todo.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- Parte 2: la imagen final ---
FROM python:3.13-slim

# Lumi corre con un usuario sin permisos de administrador.
RUN useradd --uid 10001 --no-create-home lumi \
    && install --directory --owner=lumi --group=lumi /data

COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LUMI_DATA_DIR=/data

USER lumi
EXPOSE 8000

# Docker hace esta pregunta cada 30 segundos para saber si Lumi está sana.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

CMD ["uvicorn", "lumi.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

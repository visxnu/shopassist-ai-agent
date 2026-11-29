# ---------- stage 1: build the React app ----------
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- stage 2: Python API that also serves the built app ----------
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "psycopg[binary]>=3.2"

COPY shopassist ./shopassist
COPY policies ./policies
COPY evals ./evals
COPY --from=web /web/dist ./frontend/dist

RUN useradd --create-home app && mkdir -p /app/data && chown -R app /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:' + __import__('os').environ.get('PORT', '8000') + '/health')"

# create tables + seed demo data on first start, then serve
CMD ["sh", "-c", "python -m shopassist.bootstrap && uvicorn shopassist.api:create_app --factory --host 0.0.0.0 --port ${PORT}"]

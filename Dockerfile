# Build stage: Node.js to build React frontend
FROM node:18-alpine AS frontend

# Build metadata (same commit is injected into frontend and backend)
ARG BUILD_COMMIT=dev
ARG BUILD_TIME=
ENV VITE_BUILD_COMMIT=${BUILD_COMMIT}
ENV VITE_BUILD_TIME=${BUILD_TIME}
ENV BUILD_COMMIT=${BUILD_COMMIT}
ENV BUILD_TIME=${BUILD_TIME}

# Set working directory
WORKDIR /app/ui

# Copy package files
COPY ui/package.json ui/package-lock.json* ./

# Install dependencies
RUN npm ci

# Copy source
COPY ui/ ./

# Build the frontend
RUN npm run build

# Production stage: Python to run FastAPI
FROM python:3.11-slim AS backend

ARG BUILD_COMMIT=dev
ARG BUILD_TIME=

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    APP_MODE=prod \
    BUILD_COMMIT=${BUILD_COMMIT} \
    BUILD_TIME=${BUILD_TIME}

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create app directory
WORKDIR /app

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy alembic configuration
COPY alembic.ini .
COPY alembic ./alembic

# Copy API code
COPY api ./api
COPY db ./db
COPY core ./core
COPY brokers ./brokers
COPY scripts ./scripts

# Create data directory
RUN mkdir -p /app/data

# Copy built frontend from build stage to the app root
COPY --from=frontend /app/ui/dist /app/ui/dist

# Expose port
EXPOSE 8000

# Basic container healthcheck (process/HTTP liveness).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).read()" || exit 1

# Wait for external DB (when configured), run migrations, then start the server.
CMD ["sh", "-c", "python scripts/wait_for_db.py && python -m alembic upgrade head && uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]

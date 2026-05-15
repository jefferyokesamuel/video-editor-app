#!/bin/bash
set -e

echo "=== Video Editor App Starting ==="

mkdir -p /app/uploads /app/renders

# Set defaults
DEEPSEEK_API_KEY=${DEEPSEEK_API_KEY:?"DEEPSEEK_API_KEY is required"}
PORT=${PORT:-8080}

echo "=== Starting FastAPI server on port $PORT ==="
exec uvicorn main:app --host 0.0.0.0 --port "$PORT" --workers 1

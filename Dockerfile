FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY render_webhook.py .

# Render.com (and most PaaS hosts) inject $PORT at runtime
CMD ["sh", "-c", "uvicorn render_webhook:app --host 0.0.0.0 --port ${PORT:-8000}"]

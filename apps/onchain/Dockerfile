# apps/onchain — FastAPI on Fly.io
# Built from REPO ROOT so we can COPY contracts/ + data/ into the image.
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libpq-dev curl \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install first for layer cache
COPY apps/onchain/requirements.txt /app/apps/onchain/requirements.txt
RUN pip install --no-cache-dir -r /app/apps/onchain/requirements.txt

# App code + repo-root assets main.py reads at runtime
COPY apps/onchain /app/apps/onchain
COPY contracts    /app/contracts
COPY data         /app/data

WORKDIR /app/apps/onchain

ENV PYTHONUNBUFFERED=1
ENV PORT=8080

EXPOSE 8080
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT}"]

# apps/dashboard — FastAPI on Fly.io
# Built from REPO ROOT so we can COPY data/ into the image.
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY apps/dashboard/requirements.txt /app/apps/dashboard/requirements.txt
RUN pip install --no-cache-dir -r /app/apps/dashboard/requirements.txt

COPY apps/dashboard /app/apps/dashboard
COPY data           /app/data

WORKDIR /app/apps/dashboard

ENV PYTHONUNBUFFERED=1
ENV PORT=8080

EXPOSE 8080
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT}"]

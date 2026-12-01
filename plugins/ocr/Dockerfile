FROM python:3.15.2-slim
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pillow==13.0.0
COPY plugin.toml /plugin/
COPY src/ /plugin/
COPY plugkit/ /plugin/plugkit/

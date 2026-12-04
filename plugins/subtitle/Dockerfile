FROM python:3.15.2-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY plugin.toml /plugin/
COPY src/ /plugin/
COPY plugkit/ /plugin/plugkit/

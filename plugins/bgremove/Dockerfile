FROM python:3.15.2-slim
RUN pip install --no-cache-dir pillow==13.0.0
COPY plugin.toml /plugin/
COPY src/ /plugin/
COPY plugkit/ /plugin/plugkit/

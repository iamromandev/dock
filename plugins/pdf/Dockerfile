FROM python:3.15.2-slim
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY plugin.toml /plugin/
COPY src/ /plugin/
COPY plugkit/ /plugin/plugkit/

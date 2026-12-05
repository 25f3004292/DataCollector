# infocollector in a container. Data lives in the /data volume.
#   docker build -t infocollector .
#   docker run --rm -v "$PWD/data:/data" -e ANTHROPIC_API_KEY infocollector collect "reinforcement learning"
# Site logins need a visible browser, so run `infocollector login <site>` on the host and mount data/.
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble

WORKDIR /app
COPY pyproject.toml README.md ./
COPY infocollector ./infocollector
RUN pip install --no-cache-dir . && python -m playwright install chromium

ENV INFOCOLLECTOR_HOME=/data PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
VOLUME ["/data"]
ENTRYPOINT ["infocollector"]
CMD ["--help"]

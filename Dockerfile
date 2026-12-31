FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    TOOL_EXEC_DIR=/app/geolang \
    GDAL_SKIP="VRT OGR_VRT GDALG" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers \
    PATH=/opt/venv/bin:$PATH

# osmium loads libexpat, the node of playwright loads libatomic, curl is for healthchecks
RUN apt-get -o Acquire::Retries=5 update && apt-get -o Acquire::Retries=5 install -y \
    curl \
    ca-certificates \
    libatomic1 \
    libexpat1 \
    locales \
    && echo "en_US.UTF-8 UTF-8" > /etc/locale.gen \
    && locale-gen en_US.UTF-8 \
    && update-locale LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# One venv for the API and the tools: they run in the same process now.
COPY requirements_client.txt requirements.txt /tmp/
RUN python -m venv /opt/venv \
    && pip install --no-cache-dir -r /tmp/requirements_client.txt -r /tmp/requirements.txt \
    && playwright install --with-deps chromium \
    && rm /tmp/requirements_client.txt /tmp/requirements.txt

# SELinux-friendly outputs and writable runtime mount targets
# cache is osmnx's download cache, written relative to the working directory
RUN mkdir -p /app/geolang/outputs /app/geolang/user_data /app/geolang/live_data /app/geolang/natural_earth /app/geolang/cache \
    && chown 1000:1000 /app/geolang/outputs /app/geolang/user_data /app/geolang/live_data /app/geolang/natural_earth /app/geolang/cache \
    && chmod 777 /app/geolang/outputs /app/geolang/cache

WORKDIR /app/geolang
COPY src/ ./src/

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD curl -fsS http://localhost:8080/health || exit 1
CMD ["uvicorn", "src.api.server:app", "--host", "0.0.0.0", "--port", "8080"]

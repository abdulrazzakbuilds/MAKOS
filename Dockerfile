# MCTX HTTP API server - local-first deployment image.
# Build:  docker build -t mctx .
# Run:    docker run -p 8000:8000 -v $(pwd)/artifacts:/data mctx /data
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir ".[server]"

# Run as a non-root user; artifacts live under /data
RUN useradd -m mctx && mkdir -p /data && chown mctx /data
USER mctx
VOLUME /data
EXPOSE 8000

# --read-only serves retrieval only; drop the flag to allow index/refresh
CMD ["python", "-m", "mctx.server", "/data", "--host", "0.0.0.0", "--port", "8000", "--read-only"]

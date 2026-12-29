FROM python:3.12-slim

# Install ffmpeg/ffprobe for downloaded video resolution & codec verification
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY douyin_downloader ./douyin_downloader
COPY main.py ./main.py

RUN mkdir -p /app/downloads

ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8765 \
    DOWNLOAD_DIR=/app/downloads \
    NO_BROWSER=1 \
    IN_DOCKER=1

EXPOSE 8765
VOLUME ["/app/downloads"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/config', timeout=3)" || exit 1

CMD ["python", "main.py", "--web"]

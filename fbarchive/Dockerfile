# syntax=docker/dockerfile:1
# fbarchive — runs the archiver daemon in a self-contained image.
FROM python:3.12-slim

# ffmpeg: yt-dlp merges Facebook's DASH audio+video (only used with --media all)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

COPY fbarchive ./fbarchive

# no FBARCHIVE_COOKIES: logged out unless docker-compose.yml / .env says otherwise
ENV FBARCHIVE_DATA_DIR=/data \
    FBARCHIVE_PAGES=/config/pages.csv \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
# the web UI (`serve`), when run as its own service
EXPOSE 8090
ENTRYPOINT ["python", "-m", "fbarchive"]
CMD ["daemon"]

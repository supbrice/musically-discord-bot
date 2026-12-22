# Musically Discord music bot (LAB / PORTFOLIO)
# Build:  docker build -t musically .
# Run:    docker run -d --name musically --restart unless-stopped \
#           --env-file /path/to/secret.env -v "$PWD/playlist.txt:/app/playlist.txt" musically
# secret.env holds DISCORD_MUSIC_BOT_TOKEN=... and must never be committed.
# Image build has NOT been tested yet (Docker is not installed on the build box).

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin musically

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot/ ./bot/
COPY .env.example ./
COPY playlist.txt ./
RUN chown -R musically:musically /app

USER musically

CMD ["python", "-m", "bot.main"]

# Obsession license API + Discord bot, ready for a container host (Railway, Render, Fly).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPOSSUM_BIND=0.0.0.0 \
    OPOSSUM_DB=/data/opossum.db \
    OPOSSUM_SIGNING_KEY=/app/keys/signing-key.pem \
    OPOSSUM_SIGNING_PUB=/app/keys/signing-pub.pem \
    LAUNCHER_PATH=/app/Obsession-Setup.exe \
    PORT=8840

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data
EXPOSE 8840
CMD ["bash", "start.sh"]

FROM python:3.12-slim

LABEL org.opencontainers.image.title="Cur8" \
      org.opencontainers.image.description="Repeatable, never-delete file curator - photos first" \
      org.opencontainers.image.source="https://github.com/cur8-ai/pipeline" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl 7zip tini \
      tesseract-ocr tesseract-ocr-eng poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[heif,triage,layered,phase3]"

ENV CUR8_CONFIG=/config/cur8.yml \
    PYTHONUNBUFFERED=1 \
    SQLITE_TMPDIR=/data/tmp

EXPOSE 8020

ENTRYPOINT ["tini", "--", "cur8"]
CMD ["status"]

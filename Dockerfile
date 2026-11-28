# Production image for Google Cloud Run Jobs (uses your Google AI Pro $10/mo GCP credits)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

# Install Chromium system dependencies + Noto CJK Chinese fonts for crisp poster rendering
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk \
    fonts-noto-color-emoji \
    tzdata \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml requirements.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && pip install boto3 \
    && playwright install --with-deps chromium

COPY config ./config
COPY src ./src
RUN pip install -e . --no-deps

ENTRYPOINT ["python", "-m", "daily_news"]
CMD ["run"]

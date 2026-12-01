FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

ENV DATA_DIR=/app/data \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=8741 \
    LIVE_TRADING_ENABLED=false \
    RISK_LIMITS_ENABLED=false

CMD ["python", "-m", "btc_paper"]

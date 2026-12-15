FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GEOPILOT_SCENARIO_DIR=/app/scenarios

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/app /app/backend/app
COPY scenarios /app/scenarios

RUN useradd --create-home --shell /usr/sbin/nologin geopilot \
    && chown -R geopilot:geopilot /app

USER geopilot

EXPOSE 8000

# Single worker intentionally preserves the Key-level <= 2 QPS limiter & session cache
CMD ["python", "-m", "uvicorn", "app.main:app", "--app-dir", "/app/backend", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]

# Optional headless worker container for JARVIS 24/7 background tasks
# (Local webcam biometric authentication & Windows GUI remain host-only.)
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

COPY requirements.txt .
RUN pip install --no-cache-dir requests python-dotenv numpy

COPY src/core/ ./src/core/
COPY workspace/ ./workspace/
COPY AGENTS.md .env.example ./

CMD ["python", "-c", "from core.orchestrator import load_cron_yaml; print('JARVIS worker ready. Routines:', len(load_cron_yaml('workspace/CRON.yaml')))"]

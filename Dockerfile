# UNTESTED - kept for a possible move to Azure later. Render uses render.yaml (native Python), not this.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY helpers ./helpers
COPY shared ./shared
COPY config.json .

# Don't run as root inside the container
RUN useradd --create-home appuser
USER appuser

# APP_PASSWORD and SESSION_SECRET must be given when the container starts (never baked in here)
ENV HELPERS=markupcheck
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]

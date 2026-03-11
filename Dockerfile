FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src

ENV PYTHONUNBUFFERED=1
ENV PORT=8080

CMD ["gunicorn", "-b", "0.0.0.0:8080", "src.strava_to_sheets:app", "--workers", "2", "--threads", "8", "--timeout", "120"]

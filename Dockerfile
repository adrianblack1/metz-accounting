# For DigitalOcean App Platform, Fly.io or any VM:  docker build -t metz . && docker run -p 8000:8000 --env-file .env metz
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000 HOST=0.0.0.0 \
    METZ_DAILY_AI_BUDGET_USD=5 METZ_RUNS_PER_HOUR=10 METZ_QUESTIONS_PER_HOUR=30
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY metz ./metz
COPY static ./static
COPY samples ./samples
COPY eval ./eval
COPY server.py .
RUN useradd --create-home app && mkdir data && chown app data
USER app
EXPOSE 8000
CMD ["python", "server.py"]

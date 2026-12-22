FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BIMA_HOME=/app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[postgres,otlp]"
COPY config ./config
COPY knowledge ./knowledge
COPY evals ./evals
COPY models ./models
# Not root. .bima holds the signing key and checkpoints, results the reports: the only places it writes.
RUN useradd --system --home-dir /app bima && mkdir -p .bima results && chown -R bima .bima results
USER bima
EXPOSE 8000
CMD ["uvicorn", "bima.api:app", "--host", "0.0.0.0", "--port", "8000"]

FROM python:3.12.7-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml README.md SUBMISSION.md ./
COPY src/ ./src/
COPY data/ ./data/
COPY datasets/ ./datasets/
COPY reports/ ./reports/
COPY benchmarks/ ./benchmarks/
COPY tests/ ./tests/

EXPOSE 8000

CMD ["sh", "-c", "python src/cli.py demo && python benchmarks/benchmark_pricing.py"]

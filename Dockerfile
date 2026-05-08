FROM python:3.11-slim

# Non-root user
RUN useradd -m -u 1000 assistant
WORKDIR /app

# Install dependencies first (layer cache)
COPY pyproject.toml ./
RUN pip install --no-cache-dir -e . 2>&1 | tail -5

# Copy source
COPY src/ src/
COPY scripts/ scripts/

# Data directory (mounted as volume in production)
RUN mkdir -p /data && chown assistant /data

USER assistant

ENV DATABASE_URL=sqlite+aiosqlite:////data/assistant.db

CMD ["python", "-m", "assistant.main"]

FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY sauh ./sauh
RUN pip install --no-cache-dir -e ".[live]" && useradd -m sauh
USER sauh
VOLUME ["/data"]
CMD ["python", "-m", "sauh.cli", "run", "--config", "/data/sauh.toml"]

FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md config.example.yaml ./
COPY growth_ops_engine ./growth_ops_engine

RUN pip install --no-cache-dir .
RUN mkdir -p /app/var

ENTRYPOINT ["growth-engine"]
CMD ["--help"]

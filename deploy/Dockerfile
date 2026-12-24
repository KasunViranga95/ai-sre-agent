FROM python:3.12-slim AS base
WORKDIR /app
COPY deploy/requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY sre_agent sre_agent
COPY web web
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

FROM base AS test
RUN pip install --no-cache-dir --disable-pip-version-check pytest httpx ruff pypdf
COPY ruff.toml .
COPY runner runner
COPY deploy/public_dashboards.py deploy/
COPY tests tests
CMD ["sh", "-c", "ruff check . && python -m pytest -q -p no:cacheprovider tests"]

FROM base AS app
USER 65534

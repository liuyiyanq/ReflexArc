FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir uv==0.12.5
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY shop_admin ./shop_admin
RUN uv sync --frozen --no-dev

ENV PATH=/app/.venv/bin:$PATH
EXPOSE 8000
CMD ["uvicorn", "shop_admin.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

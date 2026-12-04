FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY flowpilot ./flowpilot
RUN mkdir /data && useradd --system --uid 10001 app && chown app /data
USER app
ENV DATABASE_PATH=/data/flowpilot.db
CMD ["uvicorn", "flowpilot.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

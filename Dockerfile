FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    TARIFF_STORAGE=local TARIFF_DATA_DIR=/data/tariff-app \
    APP_AUTH_MODE=public PORT=8000 OMP_THREAD_LIMIT=1 TARIFF_REQUIRE_PERSISTENT_VOLUME=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
COPY static ./static
COPY docs ./docs
COPY restore_data.py container_entrypoint.py VERSION.txt ./
EXPOSE 8000
CMD ["python", "container_entrypoint.py"]

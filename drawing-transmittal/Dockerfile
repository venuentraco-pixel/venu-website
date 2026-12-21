# Drawing Transmittal app - container image for Synology Container Manager (or any Docker host)
FROM python:3.12-slim

# Indian Standard Time for all timestamps in the register (POSIX form, needs no extra package)
ENV TZ=IST-5:30 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRANSMITTAL_DATA_DIR=/data \
    TRANSMITTAL_PORT=8080 \
    TRANSMITTAL_IN_DOCKER=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Database, uploaded drawings and key files live here. Map it to a NAS folder so it survives updates.
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/login')" || exit 1
CMD ["python", "run_server.py"]

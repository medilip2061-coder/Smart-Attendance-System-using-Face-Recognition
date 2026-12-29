FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app

# Install minimal runtime dependency for OpenCV headless on Debian slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-web.txt .
RUN pip install --no-cache-dir -r requirements-web.txt

# Copy only the web application and Haar cascade XML (no local DB or face photos)
COPY web ./web
COPY recognisation/models/haarcascade_frontalface_default.xml ./recognisation/models/haarcascade_frontalface_default.xml

# Prepare writable persistent data directory
RUN mkdir -p /data/data/faces /data/recognisation/models /data/removed_student_faces

EXPOSE 8000

CMD ["sh", "-c", "uvicorn web.app:app --host 0.0.0.0 --port ${PORT:-8000}"]

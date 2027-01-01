FROM python:3.14.11-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY exbot exbot
RUN mkdir /data && chown 1000:1000 /data
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/exbot.db
CMD ["python", "-m", "exbot"]

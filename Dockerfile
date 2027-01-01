FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY exbot exbot
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/exbot.db
CMD ["python", "-m", "exbot"]

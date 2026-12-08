FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py index.html ./
ENV DB_PATH=/data/data.db
CMD ["python", "server.py"]


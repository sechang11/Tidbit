FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY *.py *.json ./
COPY static ./static
CMD ["python", "server.py"]

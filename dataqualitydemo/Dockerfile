FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY dq_test_server.py .

RUN useradd --system --no-create-home sim
USER sim

EXPOSE 4840
CMD ["python", "dq_test_server.py"]

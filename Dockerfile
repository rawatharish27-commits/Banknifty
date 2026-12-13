FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    BNF_TICK_PERSIST=/var/data/tick_delta.json

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /var/data

CMD ["python", "run.py", "live", "--broker", "angel", "--orderflow", "--llm", "--journal", "/var/data/signals.jsonl"]

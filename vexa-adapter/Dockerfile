# Vexa meeting-end pull adapter (NUM-1118). Runs on the box alongside the Vexa stack,
# on the same compose network so it reaches meeting-api by service name.
FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY adapter.py .

# Dedup state persists across restarts via a mounted volume at /state.
VOLUME ["/state"]
CMD ["python", "adapter.py"]

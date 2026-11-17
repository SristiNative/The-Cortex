# Minimal API image for the proxy rate-limit check.
# It imports the repo's api/limits.py and runs uvicorn the same way the release image does.
FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir \
    "fastapi>=0.156" \
    "uvicorn>=0.54" \
    "slowapi>=0.1.10" \
    "PyJWT>=2.15" \
    "python-multipart>=0.0.32"

COPY api/__init__.py /app/api/__init__.py
COPY api/limits.py /app/api/limits.py
COPY scripts/proxy_rate_limit/probe.py /app/probe.py

ENV PYTHONPATH=/app
EXPOSE 8000
CMD ["uvicorn", "probe:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "172.28.10.0/24"]

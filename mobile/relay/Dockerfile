FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app /app/app

RUN useradd --create-home --uid 10001 bigbox \
    && mkdir -p /data \
    && chown -R bigbox:bigbox /data
USER bigbox

EXPOSE 8100

CMD ["uvicorn", "app.main:app_from_environment", "--factory", "--host", "0.0.0.0", "--port", "8100", "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"]

FROM python:3.13-alpine
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MOVIE_DATA=/app/data BIND_ADDR=0.0.0.0:8091
RUN apk add --no-cache su-exec \
    && addgroup -g 1000 appuser \
    && adduser -D -u 1000 -G appuser appuser
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r /app/requirements.txt
COPY app.py services.py baidu.py p115.py indexers.py extra_sources.py media.py torrents.py scheduling.py studio.py organizer.py notifier.py mcp_server.py /app/
COPY templates /app/templates
COPY static /app/static
COPY entrypoint.sh /app/entrypoint.sh
RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh
EXPOSE 8091
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["sh", "-c", "exec gunicorn --bind \"${BIND_ADDR:-0.0.0.0:8091}\" --workers 1 --threads 4 --timeout 90 --worker-tmp-dir /dev/shm --access-logfile - app:app"]

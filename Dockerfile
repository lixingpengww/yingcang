FROM python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MOVIE_DATA=/app/data BIND_ADDR=0.0.0.0:8091
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r /app/requirements.txt
COPY app.py services.py baidu.py p115.py indexers.py extra_sources.py media.py torrents.py scheduling.py studio.py /app/
COPY templates /app/templates
COPY static /app/static
CMD ["sh", "-c", "exec gunicorn --bind \"${BIND_ADDR:-0.0.0.0:8091}\" --workers 1 --threads 4 --timeout 90 --worker-tmp-dir /dev/shm --access-logfile - app:app"]

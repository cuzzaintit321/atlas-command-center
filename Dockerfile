FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ATLAS_DB=/srv/atlas/data/atlas.db

WORKDIR /srv/atlas

RUN groupadd --gid 1000 atlas \
    && useradd --uid 1000 --gid atlas --home-dir /srv/atlas --shell /sbin/nologin --no-create-home atlas

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=atlas:atlas app ./app
RUN mkdir -p /srv/atlas/data && chown -R atlas:atlas /srv/atlas

USER atlas
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

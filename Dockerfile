FROM python:3.13-slim-bookworm
WORKDIR /app
COPY mailgw ./mailgw
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 API_HOST=0.0.0.0 API_PORT=8791
USER nobody
EXPOSE 8791
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s CMD ["python3", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:'+os.environ['API_PORT']+'/healthz', timeout=4)"]
CMD ["python3", "-m", "mailgw.server"]

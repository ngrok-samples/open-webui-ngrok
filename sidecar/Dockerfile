FROM python:3.12-slim

RUN pip install --no-cache-dir --root-user-action=ignore "ngrok==1.8.0" \
 && useradd --create-home --uid 10001 ngrok

COPY open_webui_ngrok.py /app/open_webui_ngrok.py

USER ngrok
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/open_webui_ngrok.py"]

# Image for docker-compose.yaml: runs the scraper/parser pipeline and the Streamlit app locally.
# The project folder is mounted at /workspace at run time, so code edits don't need a rebuild.
# Rebuild only when requirements.txt changes: docker compose build
FROM python:3.12-slim-bookworm

# Tesseract + Ghostscript let ocrmypdf OCR scanned reports (`parse --reparse`).
# libatomic1 is needed by Playwright's bundled Node, which installs the headless browser.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr ghostscript libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && playwright install --with-deps chromium

ENV PYTHONPATH=/workspace/src PYTHONUNBUFFERED=1
WORKDIR /workspace
EXPOSE 8501
CMD ["streamlit", "run", "app/explorer.py", "--server.address=0.0.0.0", "--server.headless=true"]

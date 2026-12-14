FROM mcr.microsoft.com/playwright/python:v1.64.1-noble

ENV PYTHONUNBUFFERED=1 \
    AMVERA=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY requirements.txt requirements-browser.txt ./
RUN python -m pip install --no-cache-dir -r requirements-browser.txt

COPY app ./app
COPY scripts ./scripts
COPY seed_data.json price_data.json ./

EXPOSE 80
CMD ["python", "-m", "scripts.startup"]

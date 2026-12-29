ARG PLAYWRIGHT_VERSION=1.66.1
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble

ARG PLAYWRIGHT_VERSION
RUN pip install --no-cache-dir playwright==${PLAYWRIGHT_VERSION}

WORKDIR /app
COPY src/sandbox/container_entry.py /app/container_entry.py
RUN chmod 0444 /app/container_entry.py

USER pwuser
ENTRYPOINT ["python3", "/app/container_entry.py"]

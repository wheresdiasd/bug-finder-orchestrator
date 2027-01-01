ARG PLAYWRIGHT_VERSION=1.66.1
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble

ARG PLAYWRIGHT_VERSION
RUN pip install --no-cache-dir playwright==${PLAYWRIGHT_VERSION}

WORKDIR /app
COPY src/sandbox/__init__.py src/sandbox/check_spec.py src/sandbox/container_entry.py /app/src/sandbox/
RUN chmod 0444 /app/src/sandbox/__init__.py /app/src/sandbox/check_spec.py /app/src/sandbox/container_entry.py
ENV PYTHONDONTWRITEBYTECODE=1

USER pwuser
ENTRYPOINT ["python3", "-m", "src.sandbox.container_entry"]

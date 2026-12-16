FROM mcr.microsoft.com/playwright/python:v1.58.0-noble

WORKDIR /app
COPY src/sandbox/container_entry.py /app/container_entry.py
RUN chmod 0444 /app/container_entry.py

USER pwuser
ENTRYPOINT ["python3", "/app/container_entry.py"]

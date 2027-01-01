FROM docker:29-cli AS docker

FROM python:3.12-slim
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /app
COPY src/sandbox/__init__.py src/sandbox/check_spec.py src/sandbox/launch.py src/sandbox/runner_service.py /app/src/sandbox/
RUN mkdir -p /run/bug-finder && chown 1000:1000 /run/bug-finder
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 1000:1000
ENTRYPOINT ["python", "-m", "src.sandbox.runner_service"]

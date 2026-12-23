# Built by ./bf from an exported branch of the website copy, never from the working folder.
FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /site
RUN chown node:node /site
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY --chown=node:node . .
ENV CI=1 WRANGLER_SEND_METRICS=false
HEALTHCHECK --interval=5s --timeout=3s --start-period=60s --start-interval=1s --retries=20 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:5173/__local/ready').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node", "scripts/dev-local.mjs", "--port", "5173", "--strict-port", "--test-verification"]

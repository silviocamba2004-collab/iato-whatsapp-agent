# Ponte openWA (SÓ PARA TESTES) — Node 22 + Chromium do Debian (funciona em amd64 e arm64)
FROM node:22.23.5-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-liberation ca-certificates zstd \
    && rm -rf /var/lib/apt/lists/*

ENV NODE_ENV=production \
    OPENWA_CHROME_PATH=/usr/bin/chromium \
    PUPPETEER_SKIP_DOWNLOAD=true

WORKDIR /bridge
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY index.mjs ./

RUN mkdir -p /bridge/sessao && chown -R node:node /bridge
USER node

EXPOSE 8002
CMD ["node", "index.mjs"]

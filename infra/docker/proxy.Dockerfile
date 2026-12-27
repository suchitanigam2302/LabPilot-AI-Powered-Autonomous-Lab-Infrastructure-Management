# The web app as plain files, behind a proxy that handles HTTPS.
FROM node:22-slim AS web
RUN mkdir /app && chown node /app
USER node
WORKDIR /app
COPY --chown=node apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --chown=node apps/web .
RUN npm run build

FROM caddy:2.10-alpine
COPY infra/proxy/Caddyfile /etc/caddy/Caddyfile
COPY --from=web /app/dist /srv
RUN SITE_ADDRESS=localhost caddy validate --config /etc/caddy/Caddyfile

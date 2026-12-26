# Development server only. The production image comes with cloud deployment (Phase 7).
FROM node:22-slim
RUN mkdir /app && chown node /app
USER node
WORKDIR /app
COPY --chown=node apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --chown=node apps/web .
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]

# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS build
WORKDIR /repo/whatsapp
COPY whatsapp/package.json whatsapp/package-lock.json whatsapp/tsconfig.json whatsapp/tsconfig.build.json ./
RUN npm ci --ignore-scripts
COPY whatsapp/src ./src
RUN npm run typecheck && npm run build && rm ../dist/node_modules && npm prune --omit=dev

FROM node:24-bookworm-slim
ENV NODE_ENV=production
WORKDIR /app
RUN mkdir -p /data/baileys && chown -R node:node /data
COPY --from=build --chown=node:node /repo/whatsapp/node_modules ./node_modules
COPY --from=build --chown=node:node /repo/dist ./dist
COPY --chown=node:node whatsapp/package.json ./package.json
USER node
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:'+(process.env.BOT_HEALTH_PORT||9100)+'/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "dist/index.js"]

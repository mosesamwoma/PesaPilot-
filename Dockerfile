# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts
COPY web/ ./
RUN npm run typecheck && npm run build

FROM python:3.12-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY server/requirements.txt ./
RUN pip install --require-hashes -r requirements.txt
RUN groupadd --gid 10001 pesapilot \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin pesapilot
COPY server/app ./app
COPY src ./src
COPY schema ./schema
COPY --from=web /web/dist ./web_dist
USER 10001:10001
EXPOSE 8000

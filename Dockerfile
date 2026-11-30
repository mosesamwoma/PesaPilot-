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
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    MPLCONFIGDIR=/tmp/mplconfig \
    MPLBACKEND=Agg
WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt \
    && groupadd --gid 10001 pesapilot \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin pesapilot
COPY app ./app
COPY src ./src
COPY scripts ./scripts
COPY schema ./schema
COPY --from=web /web/dist ./web_dist
COPY entrypoint_baileys.sh ./entrypoint_baileys.sh
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint_baileys.sh"]
CMD ["migrate"]

# One image with the whole app, for hosts that run a single container
# (Vercel's container runtime, Cloud Run, Fly). Local dev and the compose
# setup use backend/Dockerfile and frontend/Dockerfile instead.
#
# Inside the container: Next.js on $PORT, FastAPI on 127.0.0.1:8000, one
# worker process, and Postgres on 127.0.0.1:5432 unless DATABASE_URL points
# at a hosted database. See deploy/start.sh.

FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
ENV API_URL=http://127.0.0.1:8000 NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM ubuntu:24.04
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates fonts-dejavu-core libgomp1 \
      postgresql-16 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=web /usr/local/bin/node /usr/local/bin/node

RUN python3 -m venv /venv
ENV PATH=/venv/bin:/usr/lib/postgresql/16/bin:$PATH
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip uninstall -y opencv-python \
 && pip install --no-cache-dir --force-reinstall --no-deps "$(grep opencv-python-headless requirements.txt)"

COPY backend/ ./
COPY samples/ /samples/
COPY --from=web /web/.next/standalone /web/
COPY --from=web /web/.next/static /web/.next/static
COPY --from=web /web/public /web/public
COPY deploy/start.sh /start.sh
RUN chmod +x /start.sh

ENV PYTHONUNBUFFERED=1 NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 \
    SAMPLES_DIR=/samples
EXPOSE 3000
CMD ["/start.sh"]

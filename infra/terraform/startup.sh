#!/bin/bash
# Runs on every boot: installs Docker once, then (re)deploys from instance metadata.
set -euo pipefail

meta() { curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"; }

# Docker's data on the persistent disk (formatted the first time only).
DISK=/dev/disk/by-id/google-crm-data
if ! mountpoint -q /var/lib/docker; then
  blkid "$DISK" >/dev/null || mkfs.ext4 -q -m 0 "$DISK"
  mkdir -p /var/lib/docker
  grep -q crm-data /etc/fstab || echo "$DISK /var/lib/docker ext4 defaults,nofail 0 2" >> /etc/fstab
  mount /var/lib/docker
fi

if ! command -v docker >/dev/null; then
  apt-get update -q
  apt-get install -yq ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -yq docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

mkdir -p /opt/crm && cd /opt/crm
meta crm-compose > compose.yaml
meta crm-caddyfile > Caddyfile
REPO=$(meta crm-image-repo)
cat > deploy.env <<ENV
CRM_HOST=$(meta crm-host)
IMAGE_REPO=$REPO
IMAGE_TAG=${CRM_IMAGE_TAG:-$(meta crm-image-tag)}
ENV
umask 077
gcloud secrets versions access latest --secret=crm-env > .env
echo >> .env  # the secret may not end with a newline
cat deploy.env >> .env
# The simulators' basic-auth hash for Caddy, from the admin password ($ doubled for Compose).
ADMIN_PASSWORD=$(grep '^ADMIN_PASSWORD=' .env | cut -d= -f2-)
HASH=$(docker run --rm caddy:2.8-alpine caddy hash-password --plaintext "$ADMIN_PASSWORD")
echo "ADMIN_HASH=${HASH//\$/\$\$}" >> .env

gcloud auth configure-docker "${REPO%%/*}" --quiet
docker compose --env-file .env pull
docker compose --env-file .env up -d --remove-orphans
# A changed Caddyfile is a bind mount: Compose does not restart Caddy for it.
docker compose --env-file .env exec -T caddy caddy reload --config /etc/caddy/Caddyfile || true

# Search by meaning: fetch the embedding model once (kept in the ollama-data volume).
EMBED_MODEL=$(grep '^CRM_EMBED_MODEL=' .env | cut -d= -f2- || true)
if [ -n "$EMBED_MODEL" ]; then
  for _ in $(seq 30); do docker compose --env-file .env exec -T ollama ollama list >/dev/null 2>&1 && break; sleep 2; done
  docker compose --env-file .env exec -T ollama ollama pull "$EMBED_MODEL" \
    || echo "Could not pull $EMBED_MODEL; search stays lexical until the next boot" >&2
fi

# Daily database backup to Cloud Storage at 02:30 (the bucket deletes old ones).
BUCKET=$(meta crm-backups)
cat > /etc/cron.d/crm-backup <<CRON
30 2 * * * root cd /opt/crm && docker compose exec -T postgres pg_dump -U crm -Fc crm | gcloud storage cp - gs://$BUCKET/crm-\$(date +\%F).dump
CRON

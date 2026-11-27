#!/usr/bin/env bash
# Actualiza AI Job Hunter en Cloud Run y elimina las versiones (revisiones) anteriores,
# para que no queden copias viejas trabajando en paralelo.
# Uso (desde ~/ai-job-hunter en Cloud Shell):  bash deploy/redeploy.sh
set -euo pipefail
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-ai-job-hunter}"

echo "▶ Desplegando la versión nueva (3–5 min)…"
# --cpu-throttling = cobro solo por uso (CPU únicamente mientras atiende una solicitud).
gcloud run deploy "$SERVICE" --source . --region "$REGION" --quiet --cpu-throttling \
  --update-env-vars "AI_MODEL=${AI_MODEL:-claude-haiku-5-5},AI_CV_MODEL=${AI_CV_MODEL:-claude-sonnet-5-5}"

LATEST="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.latestReadyRevisionName)')"
echo "▶ Versión activa: $LATEST. Eliminando versiones anteriores…"
for REV in $(gcloud run revisions list --service "$SERVICE" --region "$REGION" --format='value(metadata.name)'); do
  if [[ "$REV" != "$LATEST" ]]; then
    gcloud run revisions delete "$REV" --region "$REGION" --quiet >/dev/null 2>&1 && echo "  eliminada: $REV" || true
  fi
done
echo "✅ Listo. Abre tu dashboard para que la app arranque."

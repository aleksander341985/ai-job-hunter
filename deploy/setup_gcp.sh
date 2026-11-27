#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# AI Job Hunter · despliegue en Google Cloud (Cloud Run + Pub/Sub + Scheduler) con Neon PostgreSQL
#
# Pensado para ejecutarse en Google Cloud Shell (ya trae gcloud autenticado).
# Antes de ejecutar (ver README → "Instalación en Google Cloud"):
#   1. secrets/client_secret_web.json  ← cliente OAuth "Aplicación web" descargado de la consola
#   2. export DATABASE_URL='postgresql://…neon.tech/neondb?sslmode=require'   (cadena de Neon)
#      export ANTHROPIC_API_KEY='sk-ant-…'
#      export DASHBOARD_PASSWORD='una-clave-fuerte'
# Uso:  bash deploy/setup_gcp.sh
# Se puede volver a ejecutar sin problema (actualiza lo que ya existe).
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

PROJECT_ID="$(gcloud config get-value project 2>/dev/null)"
[[ -n "$PROJECT_ID" ]] || { echo "Selecciona un proyecto: gcloud config set project TU-PROYECTO"; exit 1; }
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-ai-job-hunter}"
AI_MODEL="${AI_MODEL:-claude-haiku-5-5}"
AI_CV_MODEL="${AI_CV_MODEL:-claude-sonnet-5-5}"
TOPIC="gmail-job-hunter"
TZ_LIMA="America/Lima"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
RUN_SA="job-hunter-run@${PROJECT_ID}.iam.gserviceaccount.com"
PUSH_SA="job-hunter-pubsub@${PROJECT_ID}.iam.gserviceaccount.com"
OAUTH_FILE="${OAUTH_FILE:-secrets/client_secret_web.json}"

: "${DASHBOARD_PASSWORD:?Define DASHBOARD_PASSWORD}"
: "${DATABASE_URL:?Define DATABASE_URL con la cadena de conexión de Neon}"
: "${ANTHROPIC_API_KEY:?Define ANTHROPIC_API_KEY (clave de la API de Claude)}"
[[ -f "$OAUTH_FILE" ]] || { echo "Falta $OAUTH_FILE (cliente OAuth tipo «Aplicación web»). Ver README."; exit 1; }
grep -q '"web"' "$OAUTH_FILE" || { echo "$OAUTH_FILE no es de tipo «Aplicación web». Crea uno de ese tipo."; exit 1; }

echo "▶ Proyecto: $PROJECT_ID · Región: $REGION · Modelos IA: $AI_MODEL (correos) / $AI_CV_MODEL (CV)"
echo "▶ Habilitando APIs (tarda 1–2 min la primera vez)…"
gcloud services enable gmail.googleapis.com pubsub.googleapis.com run.googleapis.com \
  cloudscheduler.googleapis.com secretmanager.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com iam.googleapis.com

echo "▶ Cuentas de servicio…"
gcloud iam service-accounts describe "$RUN_SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create job-hunter-run --display-name "AI Job Hunter (Cloud Run)"
gcloud iam service-accounts describe "$PUSH_SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create job-hunter-pubsub --display-name "AI Job Hunter (Pub/Sub push)"
# Cloud Build (gcloud run deploy --source) necesita poder construir con la cuenta de cómputo por defecto.
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member "serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role roles/run.builder --condition=None >/dev/null 2>&1 || true

echo "▶ Secretos en Secret Manager…"
existing_secret() { gcloud secrets versions access latest --secret "$1" 2>/dev/null || true; }
TASK_TOKEN="${TASK_TOKEN:-$(existing_secret jh-task-token)}"; TASK_TOKEN="${TASK_TOKEN:-$(openssl rand -hex 24)}"
SESSION_SECRET="${SESSION_SECRET:-$(existing_secret jh-session-secret)}"; SESSION_SECRET="${SESSION_SECRET:-$(openssl rand -hex 32)}"
upsert_secret() {  # nombre valor
  if gcloud secrets describe "$1" >/dev/null 2>&1; then
    [[ "$(existing_secret "$1")" == "$2" ]] || printf '%s' "$2" | gcloud secrets versions add "$1" --data-file=- >/dev/null
  else
    printf '%s' "$2" | gcloud secrets create "$1" --data-file=- --replication-policy=automatic >/dev/null
  fi
  gcloud secrets add-iam-policy-binding "$1" --member "serviceAccount:$RUN_SA" \
    --role roles/secretmanager.secretAccessor >/dev/null
}
upsert_secret jh-oauth-client "$(cat "$OAUTH_FILE")"
upsert_secret jh-dashboard-password "$DASHBOARD_PASSWORD"
upsert_secret jh-task-token "$TASK_TOKEN"
upsert_secret jh-session-secret "$SESSION_SECRET"
upsert_secret jh-database-url "$DATABASE_URL"
upsert_secret jh-anthropic-key "$ANTHROPIC_API_KEY"
SECRETS="GOOGLE_OAUTH_CLIENT_JSON=jh-oauth-client:latest,DASHBOARD_PASSWORD=jh-dashboard-password:latest,TASK_TOKEN=jh-task-token:latest,SESSION_SECRET=jh-session-secret:latest,DATABASE_URL=jh-database-url:latest,ANTHROPIC_API_KEY=jh-anthropic-key:latest"

echo "▶ Pub/Sub: tópico donde Gmail publica los cambios del buzón…"
gcloud pubsub topics describe "$TOPIC" >/dev/null 2>&1 || gcloud pubsub topics create "$TOPIC"
gcloud pubsub topics add-iam-policy-binding "$TOPIC" \
  --member "serviceAccount:gmail-api-push@system.gserviceaccount.com" --role roles/pubsub.publisher >/dev/null

echo "▶ Desplegando en Cloud Run (construye la imagen; tarda 3–5 min)…"
gcloud run deploy "$SERVICE" --source . --region "$REGION" --service-account "$RUN_SA" \
  --allow-unauthenticated --max-instances 1 --min-instances 0 --memory 512Mi --timeout 900 \
  --cpu-throttling \
  --set-secrets "$SECRETS" \
  --set-env-vars "AI_MODEL=${AI_MODEL},AI_CV_MODEL=${AI_CV_MODEL},PUBSUB_TOPIC=projects/${PROJECT_ID}/topics/${TOPIC},PUBSUB_SERVICE_ACCOUNT=${PUSH_SA}"
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')"
gcloud run services update "$SERVICE" --region "$REGION" \
  --update-env-vars "PUBLIC_URL=${URL},PUBSUB_AUDIENCE=${URL}/pubsub/push" >/dev/null

echo "▶ Suscripción push autenticada (OIDC) hacia ${URL}/pubsub/push…"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member "serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com" \
  --role roles/iam.serviceAccountTokenCreator --condition=None >/dev/null
if gcloud pubsub subscriptions describe "${TOPIC}-push" >/dev/null 2>&1; then
  gcloud pubsub subscriptions update "${TOPIC}-push" --push-endpoint "${URL}/pubsub/push" \
    --push-auth-service-account "$PUSH_SA" --push-auth-token-audience "${URL}/pubsub/push" >/dev/null
else
  gcloud pubsub subscriptions create "${TOPIC}-push" --topic "$TOPIC" --ack-deadline 600 \
    --push-endpoint "${URL}/pubsub/push" --push-auth-service-account "$PUSH_SA" \
    --push-auth-token-audience "${URL}/pubsub/push" --min-retry-delay 30s --max-retry-delay 600s
fi

echo "▶ Tareas programadas (hora de Lima)…"
job() {  # nombre cron ruta
  local args=(--location "$REGION" --schedule "$2" --time-zone "$TZ_LIMA" --uri "${URL}$3"
              --http-method POST --headers "X-Task-Token=${TASK_TOKEN}" --attempt-deadline 600s)
  if gcloud scheduler jobs describe "$1" --location "$REGION" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "$1" "${args[@]}" >/dev/null
  else
    gcloud scheduler jobs create http "$1" "${args[@]}" >/dev/null
  fi
}
job jh-renew-watch "17 6 * * *" "/tasks/renew-watch"    # renueva el watch cada día (vence a los 7 días)
job jh-daily-digest "0 8 * * *" "/tasks/daily-digest"  # resumen diario a las 08:00
job jh-sync "41 */3 * * *" "/tasks/sync"              # respaldo cada 3 h por si se pierde una notificación

cat <<EOF

══════════════════════════════════════════════════════════════════════
✅ AI Job Hunter desplegado

  Dashboard:  ${URL}

  ÚLTIMO PASO (una sola vez):
  1. En Google Cloud Console → APIs y servicios → Credenciales → tu cliente
     «AI Job Hunter Web» → «URI de redireccionamiento autorizados», agrega:

        ${URL}/oauth/callback

     y guarda (Google puede tardar unos minutos en aplicarlo).
  2. Abre ${URL}, entra con tu contraseña y pulsa «Conectar Gmail».
     Al conectar se activa el tiempo real y empieza el análisis de los últimos 60 días.
  3. Para que Gmail no se desconecte cada 7 días, en Google Auth Platform:
     · Información de la marca → Página principal: ${URL}
                               → Política de privacidad: ${URL}/privacidad
     · Público → «Publicar app» → En producción.
══════════════════════════════════════════════════════════════════════
EOF

#!/usr/bin/env bash
# Deploy the explorer to Cloud Run. Run from the project folder in Git Bash, with gcloud signed in and
# your project set (gcloud config set project <id>).
#
#   bash deploy/cloudrun.sh            # deploy with the current data/disclosures.db
#   bash deploy/cloudrun.sh --refresh  # run the pipeline in Docker first (new filings), then deploy
#
# Deploys the files as they are in this folder now (committed or not). The site is open to anyone;
# the database is read-only on the server, and at most 3 instances run.
# Override: SERVICE=... REGION=... BASE_PATH=... bash deploy/cloudrun.sh
set -euo pipefail

SERVICE="${SERVICE:-govt-stock-trades}"
REGION="${REGION:-us-west1}"
REPO="${REPO:-govt-stock-trades}"
BASE_PATH="${BASE_PATH:-stock-trades}"   # served at https://ecarleton.com/stock-trades via deploy/cloudflare-worker.js
# Streamlit refuses live (WebSocket) connections from pages served at another address unless that
# address is listed here: the public site is ecarleton.com, the service itself is *.run.app.
PUBLIC_ORIGIN="${PUBLIC_ORIGIN:-https://ecarleton.com}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PROJECT="$(gcloud config get-value project 2>/dev/null)"
[[ -n "$PROJECT" ]] || { echo "Set a project first: gcloud config set project <id>"; exit 1; }
SA="$SERVICE-run@$PROJECT.iam.gserviceaccount.com"

if [[ "${1:-}" == "--refresh" ]]; then
    echo "Refreshing data/disclosures.db (index + download + parse) ..."
    docker compose build app
    docker compose run --rm -T app python -m govt_stock_trades run
fi
[[ -f data/disclosures.db ]] || { echo "No data/disclosures.db yet. Run: bash deploy/cloudrun.sh --refresh"; exit 1; }

gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

# The app runs as its own service account, with no permissions: it needs nothing from Google Cloud.
if ! gcloud iam service-accounts describe "$SA" >/dev/null 2>&1; then
    gcloud iam service-accounts create "$SERVICE-run" --display-name "govt-stock-trades Cloud Run app"
fi

# has_binding <member> <role> <get-iam-policy command words...>: read-only permission check.
has_binding() {
    local member="$1" role="$2"; shift 2
    "$@" --flatten "bindings[].members" --filter "bindings.members:$member" \
        --format "value(bindings.role)" 2>/dev/null | tr -d '\r' | grep -qx "$role"
}

REV="$(git rev-parse --short HEAD 2>/dev/null || echo nocommit)"
TAG="$REV$([[ -n "$(git status --porcelain)" ]] && echo -modified)-$(date +%Y%m%d-%H%M%S)"
IMAGE="$REGION-docker.pkg.dev/$PROJECT/$REPO/app:$TAG"
echo "Project $PROJECT, service $SERVICE in $REGION, image tag $TAG"

BUILD_SA="$(gcloud projects describe "$PROJECT" --format 'value(projectNumber)')-compute@developer.gserviceaccount.com"
if ! has_binding "serviceAccount:$BUILD_SA" roles/cloudbuild.builds.builder gcloud projects get-iam-policy "$PROJECT"; then
    echo "Cloud Build needs one permission first. Run this once, then deploy again:"
    echo "  gcloud projects add-iam-policy-binding $PROJECT --member serviceAccount:$BUILD_SA --role roles/cloudbuild.builds.builder --condition None"
    exit 1
fi

gcloud artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1 \
    || gcloud artifacts repositories create "$REPO" --repository-format docker --location "$REGION"

gcloud builds submit --config deploy/cloudbuild.yaml --substitutions "_IMAGE=$IMAGE" .

# Session affinity keeps a browser tab on one instance; at most 3 instances caps the cost.
gcloud run deploy "$SERVICE" --image "$IMAGE" --region "$REGION" \
    --service-account "$SA" \
    --clear-secrets \
    --set-env-vars "STREAMLIT_SERVER_BASE_URL_PATH=$BASE_PATH,STREAMLIT_SERVER_CORS_ALLOWED_ORIGINS=$PUBLIC_ORIGIN" \
    --memory 1Gi --cpu 1 --concurrency 20 --cpu-boost \
    --min-instances 0 --max-instances 3 \
    --session-affinity --timeout 3600 \
    --allow-unauthenticated

echo
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')"
echo "Deployed: $URL/$BASE_PATH/   (public address: https://ecarleton.com/$BASE_PATH, via the Cloudflare Worker)"
echo "If $URL differs from UPSTREAM in deploy/cloudflare-worker.js, update the Worker."

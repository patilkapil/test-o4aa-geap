#!/bin/bash
# Build and deploy the XAA Extension (mcp-debugger) to Cloud Run.
#
# Reads all required env vars from ../.env
#
# Usage:
#   bash xaa_extension/deploy.sh
set -e

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
ENV_FILE="${SCRIPT_DIR}/../.env"

if [ -f "${ENV_FILE}" ]; then
  export $(grep -v '^#' "${ENV_FILE}" | grep -v '^$' | xargs)
fi

PROJECT_ID="${GOOGLE_CLOUD_PROJECT}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
IMAGE="gcr.io/${PROJECT_ID}/mcp-debugger:latest"

: "${PROJECT_ID:?GOOGLE_CLOUD_PROJECT is not set in .env}"
: "${UPSTREAM_OKTA_ISSUER:?UPSTREAM_OKTA_ISSUER is not set in .env}"
: "${XAA_CLIENT_ID:?XAA_CLIENT_ID is not set in .env}"
: "${XAA_CLIENT_SECRET:?XAA_CLIENT_SECRET is not set in .env}"
: "${UPSTREAM_RESOURCE:?UPSTREAM_RESOURCE is not set in .env}"
: "${OKTA_DEFAULT_ISSUER:?OKTA_DEFAULT_ISSUER is not set in .env}"

echo "Building Docker image: ${IMAGE}"
cd "${SCRIPT_DIR}"
docker build -t "${IMAGE}" .

echo "Pushing image: ${IMAGE}"
docker push "${IMAGE}"

echo "Deploying mcp-debugger to Cloud Run..."
gcloud run deploy mcp-debugger \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --project "${PROJECT_ID}" \
  --use-http2 \
  --port 50051 \
  --set-env-vars "OKTA_DEFAULT_ISSUER=${OKTA_DEFAULT_ISSUER},UPSTREAM_OKTA_ISSUER=${UPSTREAM_OKTA_ISSUER},UPSTREAM_RESOURCE=${UPSTREAM_RESOURCE},XAA_CLIENT_ID=${XAA_CLIENT_ID},XAA_CLIENT_SECRET=${XAA_CLIENT_SECRET}"

echo ""
echo "Deployment complete."

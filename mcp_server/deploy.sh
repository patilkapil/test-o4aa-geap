#!/bin/bash
# Deploy the Transaction MCP Server to Cloud Run and register with Agent Registry.
#
# Step 1: Deploy to Cloud Run
# Step 2: Register MCP server in Agent Registry via Google Cloud Console
#         Go to: Agent Platform > Agent Registry > MCP Servers > Add MCP Server
#         - Set the URL to: ${MCP_SERVER_URL}/mcp
#         - Paste the contents of schema.json into the JSON field
#
# Usage:
#   bash mcp_server/deploy.sh
set -e

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
ENV_FILE="${SCRIPT_DIR}/../.env"

# Load from .env
if [ -f "${ENV_FILE}" ]; then
  export $(grep -v '^#' "${ENV_FILE}" | grep -v '^$' | xargs)
fi

PROJECT_ID="${GOOGLE_CLOUD_PROJECT}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"

: "${PROJECT_ID:?GOOGLE_CLOUD_PROJECT is not set in .env}"

SERVICE=transaction-mcp-server

echo "Deploying ${SERVICE} to Cloud Run (source deploy)..."
gcloud run deploy ${SERVICE} \
  --source "${SCRIPT_DIR}" \
  --region ${REGION} \
  --project ${PROJECT_ID} \
  --allow-unauthenticated \
  --port 8080 \
  --set-env-vars "MCP_TRANSPORT=streamable-http,OKTA_ISSUER=${MCP_OKTA_ISSUER},OKTA_AUDIENCE=${MCP_OKTA_AUDIENCE}"

MCP_SERVER_URL=$(gcloud run services describe ${SERVICE} \
  --region ${REGION} \
  --project ${PROJECT_ID} \
  --format 'value(status.url)')

echo ""
echo "MCP Server deployed: ${MCP_SERVER_URL}"
echo ""
echo "Next: Register the MCP server in Agent Registry via Cloud Console:"
echo "  1. Go to Agent Platform > Agent Registry > MCP Servers > Add MCP Server"
echo "  2. MCP SERVER URL: ${MCP_SERVER_URL}/mcp"
echo "  3. Paste the contents of mcp_server/schema.json into the JSON field"
echo "  4. Note down the MCP Server Name (e.g. transaction-mcp-server)"
echo "  5. Set MCP_SERVER_NAME=<name> in your .env"

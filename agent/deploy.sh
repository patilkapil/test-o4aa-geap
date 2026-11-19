#!/bin/bash
# Deploy the Bank Transaction ADK agent to Vertex AI Agent Engine.
#
# If GEMINI_AGENT_RESOURCE_NAME is set in .env, updates the existing instance
# in place (--agent_engine_id) -- same resource ID, no billing gap.
# If not set, creates a new instance and writes the resource name back to .env.
#
# Prerequisites:
#   1. MCP server deployed to Cloud Run and registered in Agent Registry
#      (see mcp_server/deploy.sh)
#   2. Agent Gateway created:
#      gcloud alpha network-services agent-gateways create ${AGENT_GATEWAY_NAME} \
#        --location=${REGION} --project=${PROJECT_ID}
#   3. IAM: allow all Vertex AI agents to read Agent Registry
#      gcloud projects add-iam-policy-binding ${PROJECT_ID} \
#        --member="principalSet://agents.global.org-${ORG_ID}.system.id.goog/attribute.platformContainer/aiplatform/projects/${PROJECT_NUMBER}" \
#        --role="roles/agentregistry.viewer"
#
# Usage:
#   bash agent/deploy.sh
#   (ORG_ID must be set in .env or exported before running)
set -e

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
ENV_FILE="${SCRIPT_DIR}/../.env"

# Load from .env
if [ -f "${ENV_FILE}" ]; then
  export $(grep -v '^#' "${ENV_FILE}" | grep -v '^$' | xargs)
fi

PROJECT_ID="${GOOGLE_CLOUD_PROJECT}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
AGENT_GATEWAY_NAME="${AGENT_GATEWAY_NAME:-${REGION}-gw}"

: "${PROJECT_ID:?GOOGLE_CLOUD_PROJECT is not set in .env}"
: "${ORG_ID:?ORG_ID is not set in .env}"
: "${MCP_SERVER_NAME:?MCP_SERVER_NAME is not set in .env}"

export PROJECT_NUMBER=$(gcloud projects describe ${PROJECT_ID} --format="value(projectNumber)")

# ── Check for existing instance (update in place vs fresh deploy) ─────────────
EXISTING=$(grep -E '^GEMINI_AGENT_RESOURCE_NAME=' "${ENV_FILE}" 2>/dev/null | cut -d= -f2- | tr -d '[:space:]')
ENGINE_ID=""
if [ -n "${EXISTING}" ]; then
  ENGINE_ID=$(echo "${EXISTING}" | awk -F'/' '{print $NF}')
  echo "Existing agent instance found: ${EXISTING}"
  echo "Will update in place using --agent_engine_id=${ENGINE_ID}"
  echo ""
else
  echo "No existing agent instance found -- fresh deployment."
  echo ""
fi

# ── Generate agent_engine_config.json ─────────────────────────────────────────
echo "Generating agent_engine_config.json..."
cat > "${SCRIPT_DIR}/agent_engine_config.json" <<EOF
{
  "agent_gateway_config": {
    "agent_to_anywhere_config": {
      "agent_gateway": "projects/${PROJECT_ID}/locations/${REGION}/agentGateways/${AGENT_GATEWAY_NAME}"
    }
  },
  "identity_type": "AGENT_IDENTITY",
  "env_vars": {
    "GOOGLE_API_PREVENT_AGENT_TOKEN_SHARING_FOR_GCP_SERVICES": "False",
    "MCP_SERVER_NAME": "${MCP_SERVER_NAME}",
    "OKTA_MGMT_API_TOKEN": "${OKTA_MGMT_API_TOKEN}",
    "OKTA_AGENT_APP_ID": "${OKTA_AGENT_APP_ID}",
    "OKTA_DOMAIN": "${OKTA_DOMAIN}"
  }
}
EOF

# ── Deploy ─────────────────────────────────────────────────────────────────────
# Run uv from repo root so .venv is created there, not inside agent/
# This prevents the .venv from being packaged into the upload (8MB limit)
REPO_ROOT="${SCRIPT_DIR}/.."

echo "Deploying agent to Agent Engine..."
cd "${REPO_ROOT}"

if [ -n "${ENGINE_ID}" ]; then
  DEPLOY_OUTPUT=$(uv run adk deploy agent_engine \
    --display_name "bank-transaction-agent" \
    --project "${PROJECT_ID}" \
    --region "${REGION}" \
    --agent_engine_config_file "${SCRIPT_DIR}/agent_engine_config.json" \
    --agent_engine_id "${ENGINE_ID}" \
    "${SCRIPT_DIR}/" 2>&1 | tee /dev/stderr)
else
  DEPLOY_OUTPUT=$(uv run adk deploy agent_engine \
    --display_name "bank-transaction-agent" \
    --project "${PROJECT_ID}" \
    --region "${REGION}" \
    --agent_engine_config_file "${SCRIPT_DIR}/agent_engine_config.json" \
    "${SCRIPT_DIR}/" 2>&1 | tee /dev/stderr)
fi

# ── Write new resource name back to .env ──────────────────────────────────────
NEW_RESOURCE=$(echo "${DEPLOY_OUTPUT}" | grep -oE 'projects/[^ ]+/reasoningEngines/[0-9]+' | tail -1)

if [ -n "${NEW_RESOURCE}" ]; then
  if grep -q '^GEMINI_AGENT_RESOURCE_NAME=' "${ENV_FILE}" 2>/dev/null; then
    sed -i.bak "s|^GEMINI_AGENT_RESOURCE_NAME=.*|GEMINI_AGENT_RESOURCE_NAME=${NEW_RESOURCE}|" "${ENV_FILE}"
    rm -f "${ENV_FILE}.bak"
  else
    echo "GEMINI_AGENT_RESOURCE_NAME=${NEW_RESOURCE}" >> "${ENV_FILE}"
  fi
  echo ""
  echo ".env updated: GEMINI_AGENT_RESOURCE_NAME=${NEW_RESOURCE}"
else
  echo ""
  echo "Could not auto-detect resource name from deploy output."
  echo "Find it in: https://console.cloud.google.com/agent-registry (Agent Engine tab)"
  echo "Then set GEMINI_AGENT_RESOURCE_NAME in .env"
fi

echo ""
if [ -n "${ENGINE_ID}" ]; then
  echo "Deployment complete. Existing instance updated in place -- resource ID unchanged."
else
  echo "Deployment complete. New instance created."
fi

#!/usr/bin/env bash
# Signs the Azure CLI in from a GitHub job, with GitHub's own token instead of a password. The job needs
# "id-token: write" and AZURE_CLIENT_ID and AZURE_TENANT_ID, which bootstrap/ puts in its environment.
# GitHub's token lasts minutes, so use the CLI soon after this.
set -euo pipefail

if [ -z "${AZURE_CLIENT_ID:-}" ] || [ -z "${AZURE_TENANT_ID:-}" ]; then
  echo "::error::This workflow is not set up yet. Run make bootstrap first: README.md, Deploying from GitHub."
  exit 1
fi
token="$(curl --silent --show-error --fail --header "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=api://AzureADTokenExchange" | jq --exit-status --raw-output .value)"
echo "::add-mask::$token"
az login --service-principal --username "$AZURE_CLIENT_ID" --tenant "$AZURE_TENANT_ID" \
  --federated-token "$token" --output none

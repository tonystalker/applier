#!/usr/bin/env bash
# Google CASA AL1 (Tier 2) OWASP ZAP Baseline Pre-Scan Script
# Usage: ./scripts/casa_zap_baseline.sh [TARGET_URL]
set -euo pipefail

TARGET_URL="${1:-http://host.docker.internal:8001}"
REPORT_DIR="${REPORT_DIR:-./zap-reports}"
mkdir -p "${REPORT_DIR}"

echo "[CASA-ZAP] Running OWASP ZAP Baseline scan against ${TARGET_URL}..."
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  -v "$(pwd)/scripts:/zap/wrk/scripts:ro" \
  -v "$(pwd)/${REPORT_DIR}:/zap/wrk/reports:rw" \
  ghcr.io/zaproxy/zaproxy:stable \
  zap-baseline.py \
  -t "${TARGET_URL}/openapi.json" \
  -f openapi \
  -c /zap/wrk/scripts/casa_zap_rules.tsv \
  -r /zap/wrk/reports/casa_zap_baseline.html \
  -J /zap/wrk/reports/casa_zap_baseline.json \
  -I

echo "[CASA-ZAP] Scan complete. Reports written to ${REPORT_DIR}/"

#!/usr/bin/env bash
# Build the dashboard as static files served by the FIOS backend (backend/app/dashboard).
# Needs Node.js only on the machine that builds it; the computer running FIOS needs Python alone.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root/frontend"
[ -d node_modules ] || npm ci --legacy-peer-deps
rm -rf out
STATIC_EXPORT=1 NEXT_PUBLIC_API_URL="" NEXT_TELEMETRY_DISABLED=1 npx next build
rm -rf "$root/backend/app/dashboard"
cp -r out "$root/backend/app/dashboard"
echo "dashboard built: backend/app/dashboard ($(du -sh "$root/backend/app/dashboard" | cut -f1))"

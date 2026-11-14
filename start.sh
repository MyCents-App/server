#!/bin/sh
# Container entrypoint (Dockerfile). Render sets $PORT; 8080 matches local dev.
set -e

# The Firebase service account normally arrives as a Render Secret File at
# /etc/secrets/firebase-service-account.json (GOOGLE_APPLICATION_CREDENTIALS
# in render.yaml). Where secret files are unavailable, paste the JSON into
# FIREBASE_SERVICE_ACCOUNT_JSON instead and it is written out here.
if [ -n "$FIREBASE_SERVICE_ACCOUNT_JSON" ]; then
    umask 077
    printf '%s' "$FIREBASE_SERVICE_ACCOUNT_JSON" > /tmp/firebase-service-account.json
    export GOOGLE_APPLICATION_CREDENTIALS=/tmp/firebase-service-account.json
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}"

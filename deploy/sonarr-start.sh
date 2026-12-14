#!/bin/sh
set -eu

# Fresh deployments use a separate private key. Older .env files still use
# their original key so existing managed deployments remain reachable.
if [ -n "${SONARR_API_KEY:-}" ]; then
    SONARR__AUTH__APIKEY="$SONARR_API_KEY"
elif [ -n "${MIKAN_SONARR_SECRET:-}" ]; then
    SONARR__AUTH__APIKEY="$(printf 'mikan115-sonarr-v1:%s' "$MIKAN_SONARR_SECRET" | sha256sum | awk '{print $1}')"
else
    echo 'Sonarr requires the private deployment configuration.' >&2
    exit 1
fi
export SONARR__AUTH__APIKEY
unset MIKAN_SONARR_SECRET SONARR_API_KEY
exec /init

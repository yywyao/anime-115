#!/bin/sh
set -eu
umask 077
cd /opt/openlist
if [ ! -w data ] || [ ! -x data ]; then
  echo 'OpenList data directory is not writable by UID 1001' >&2
  exit 1
fi
if [ ! -f data/.mikan115-initialized ]; then
  test -n "${OPENLIST_ADMIN_PASSWORD:-}" || { echo 'OPENLIST_ADMIN_PASSWORD is required' >&2; exit 1; }
  # v4.2.10 bootstraps the account from the inherited environment. Its CLI
  # may exit zero on a missing account. Suppress first-run console output.
  if ! ./openlist admin 2>/dev/null | grep -Fx "Admin user's username: admin" >/dev/null; then
    echo 'OpenList administrator initialization could not be verified' >&2
    exit 1
  fi
  touch data/.mikan115-initialized
fi
unset OPENLIST_ADMIN_PASSWORD
exec ./openlist server --no-prefix

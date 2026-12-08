#!/bin/sh
# Make sure the data volume is writable, then drop root and run the app.
set -e
mkdir -p "$DATA_DIR/uploads"
if [ "$(id -u)" = "0" ]; then
  chown -R app:app "$DATA_DIR"
  exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"

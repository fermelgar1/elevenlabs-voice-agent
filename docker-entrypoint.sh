#!/bin/sh
# El volumen de Fly se monta en /data como root: se le da al usuario `app` y se sueltan privilegios.
set -e
if [ "$(id -u)" = "0" ]; then
    chown -R app:app /data
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"

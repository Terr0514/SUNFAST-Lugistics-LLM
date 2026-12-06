#!/bin/sh
# Arranque para el despliegue: migra, siembra los datos si hace falta y sirve.
#
# Lo llama el hosting en cada arranque del contenedor. Es idempotente:
# ejecutarlo varias veces no duplica ni rompe nada.
#
# Se sirve con uvicorn sobre la app ASGI unificada, que atiende a la vez la
# web de Django (/), el servidor MCP (/mcp) y el health check (/salud).

set -eu

# Se usa `python3` y se cae a `python` si aquel no existe: en macOS solo hay
# `python3`, y en los contenedores de la mayoría de hostings solo `python`.
if command -v python >/dev/null 2>&1; then
    PY=python
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "No se encontró ningún intérprete de Python." >&2
    exit 1
fi

echo ""
echo "  Sunfast Logistics — arranque"
echo "  ────────────────────────────────────────────"

# Puerto: lo asigna el hosting. 8080 como respaldo en local.
PORT="${PORT:-8080}"

# --- Migraciones -------------------------------------------------------------
echo "  Aplicando migraciones..."
"$PY" manage.py migrate --noinput

# --- Datos de siembra --------------------------------------------------------
# Solo en el primer arranque: si ya hay viajes, no se toca nada. Así un
# reinicio del contenedor no pisa los cambios que se hayan hecho.
VIAJES=$("$PY" -c "
import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sunfastllm.settings')
django.setup()
from operacion.models import Viaje
print(Viaje.objects.count())
" 2>/dev/null || echo "0")

if [ "$VIAJES" = "0" ]; then
    echo "  Base de datos vacía: cargando datos de ejemplo..."
    if [ -f datos/dominio.json ]; then
        "$PY" manage.py importar_dominio datos/dominio.json
    else
        echo "  Aviso: no se encuentra datos/dominio.json" >&2
    fi
else
    echo "  Ya hay $VIAJES viajes: no se siembra nada."
fi

# --- Perfiles de usuario -----------------------------------------------------
# El JSON trae los usuarios (email, nombre, rol) pero no contraseñas: esas no
# deben estar en el repositorio. Si la contraseña está en el entorno, se crean
# las cuentas; si no, se avisa y se sigue.
if [ -n "${SUNFAST_CONTRASENA_INICIAL:-}" ]; then
    echo "  Creando perfiles de usuario..."
    "$PY" manage.py crear_perfiles datos/dominio.json \
        --contrasena "$SUNFAST_CONTRASENA_INICIAL"
else
    SIN_PERFIL=$("$PY" -c "
import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sunfastllm.settings')
django.setup()
from django.contrib.auth.models import User
print(User.objects.filter(perfil__isnull=True).count())
" 2>/dev/null || echo "0")

    if [ "$SIN_PERFIL" != "0" ]; then
        echo ""
        echo "  Aviso: hay $SIN_PERFIL cuenta(s) sin perfil, así que no pueden"
        echo "  entrar. Define SUNFAST_CONTRASENA_INICIAL en el entorno para"
        echo "  que se creen solas, o entra en la consola del servicio y ejecuta:"
        echo "     python manage.py crear_perfiles --contrasena 'la-que-sea'"
        echo ""
    fi
fi

# --- Servidor ----------------------------------------------------------------
echo "  Sirviendo en el puerto $PORT ..."
echo ""
exec "$PY" -m uvicorn sunfastllm.asgi_unificado:app \
    --host 0.0.0.0 \
    --port "$PORT" \
    --workers 1 \
    --timeout-keep-alive 30

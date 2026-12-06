#!/bin/sh
# Arranque del servidor MCP de Sunfast Logistics para Claude Code.
#
# Por qué no usamos `uv run`:
# Claude Code lanza los servidores MCP con un entorno mínimo, no con tu
# shell interactivo. Ese PATH (/usr/bin:/bin:...) no incluye ~/.local/bin,
# que es donde vive `uv`, así que `uv run` fallaría con "command not found".
#
# Por qué no usamos `dirname "$0"`:
# El directorio de trabajo del proceso no es necesariamente la raíz del
# proyecto. Se resuelve la ruta del script a una absoluta y de ahí se sube.
#
# El intérprete del venv ya trae Django y el SDK de MCP instalados.

set -eu

# Ruta absoluta de este script, sin depender del directorio actual.
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)

# La raíz del proyecto es el directorio padre de mcp_sunfast/.
PROYECTO=$(dirname -- "$SCRIPT_DIR")

PYTHON="$PROYECTO/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    echo "No se encuentra el intérprete del proyecto en $PYTHON" >&2
    echo "Recrea el entorno con:  cd '$PROYECTO' && uv sync" >&2
    exit 1
fi

# PYTHONPATH asegura que `python -m mcp_sunfast` encuentre el paquete aunque
# el directorio actual sea otro. -u evita el búfer, que rompería el protocolo.
PYTHONPATH="$PROYECTO${PYTHONPATH:+:$PYTHONPATH}" \
    exec "$PYTHON" -u -m mcp_sunfast servir

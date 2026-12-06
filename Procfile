# Procesos para plataformas que usan Procfile (Heroku, Railway, etc.).
#
# Desde que existe la app ASGI unificada, un solo proceso sirve todo:
#   /       la web de Django
#   /mcp    el servidor MCP
#   /salud  el health check
#
# Por eso el Procfile es una sola línea. El script de arranque aplica las
# migraciones y siembra los datos antes de servir.

web: sh scripts/arranque_produccion.sh

# Procesos para el despliegue (Render, Railway, Heroku y similares).
#
# Hay DOS servicios independientes:
#
#   web  — la interfaz de Django (listado de viajes, importar/exportar, admin)
#   mcp  — el servidor MCP que consume Claude
#
# En la mayoría de plataformas se define un servicio por proceso, apuntando
# cada uno a una línea de este archivo. Si solo puedes levantar uno, el
# interesante para Claude es `mcp`.
#
# Antes del primer arranque hay que aplicar migraciones y cargar los datos:
#   python manage.py migrate
#   python manage.py importar_dominio datos.json

web: gunicorn sunfastllm.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --timeout 120

mcp: uvicorn mcp_sunfast.server_http:crear_app --factory --host 0.0.0.0 --port $PORT

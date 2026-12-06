# SunfastLLM

Proyecto Django gestionado con [uv](https://docs.astral.sh/uv/).

## Requisitos

- `uv` en `~/.local/bin/uv`
- Python 3.13 (gestionado por uv, no hace falta instalarlo aparte)

## Primeros pasos

```sh
export PATH="$HOME/.local/bin:$PATH"   # uv vive aquí
cd ~/Desktop/proyecto

uv sync                 # recrea el entorno desde pyproject.toml
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

Abre http://127.0.0.1:8000/ y http://127.0.0.1:8000/admin/

## Estructura

```
manage.py              # utilidad de línea de comandos de Django
sunfastllm/            # configuración del proyecto
  settings.py          # ajustes (SECRET_KEY, DEBUG, MARGEN_OBJETIVO)
  urls.py              # enrutado raíz
operacion/             # dominio: viajes, costos de proveedor, documentos
  models.py            # Empresa, Proveedor, Perfil, Viaje, Documento,
                       #   CostoProveedor, ViajePublico
  services.py          # análisis de márgenes y conciliación de costos
  management/commands/
    importar_dominio.py  # carga el JSON de dominio
ingest/                # cargador genérico de CSV/JSON
  parsers.py           # lectura de CSV y JSON
  services.py          # carga transaccional a la base de datos
```

## Aplicaciones

### `operacion` — dominio del negocio

Modelo relacional de viajes de carga. La decisión de diseño central es la
**separación público / interno**:

| Público (rol `cliente`) | Interno (solo rol `equipo`) |
|---|---|
| folio, ruta, fechas, unidad, operador | proveedor, costo del proveedor |
| precio al cliente | documentos con `interno=True` |
| documentos no internos | margen y utilidad |

La barrera está en `Viaje.objects.visible_para(user)`. Para un cliente
devuelve `ViajePublico` — un objeto sin los campos internos — y la consulta
SQL proyecta **solo** las columnas permitidas.

> **Nota sobre `defer()`:** no sirve como control de acceso. Solo evita cargar
> la columna en la primera consulta; al acceder al atributo, Django vuelve a
> consultar y devuelve el dato. La barrera aquí es `values()` con proyección
> explícita, más un objeto que no tiene el atributo.

Cargar datos:

```sh
uv run python manage.py importar_dominio datos.json
uv run python manage.py importar_dominio datos.json --limpiar   # reinicia
uv run python manage.py importar_dominio datos.json --seco      # simula
```

El comando es idempotente: correrlo dos veces actualiza, no duplica.

### El ciclo descargar → editar → resubir

La idea: el usuario descarga los datos, los edita donde quiera (Excel, VS
Code) y los vuelve a subir. **Nada se guarda hasta que confirma.**

```
/operacion/                    listado de viajes
/operacion/importar/           subir archivo → vista previa del diff
/operacion/descargar/json/     ciclo completo, con documentos anidados
/operacion/descargar/csv/      plano, para Excel
/operacion/descargar/documentos-csv/   documentos sueltos, enlazados por folio
```

El flujo es en **dos fases**, y es deliberado:

1. `analizar(archivo)` compara contra la base y **no escribe nada**.
2. `aplicar()` escribe, en una sola transacción, solo si confirmas.

Así un archivo incompleto o filtrado no borra datos por accidente.

**Borrar un viaje** — añade la columna `_accion` y escribe `borrar`:

```csv
folio,empresa,precio_cliente,_accion
20418,Agrícola Demo Uno,75000,
20377,Empaques Demo Dos,39000,borrar
```

Sin columna, no se borra nada. El archivo nunca elimina por omisión.

**Decisiones del formato:**

| | JSON | CSV |
|---|---|---|
| Documentos | anidados en cada viaje | archivo aparte, enlazado por `folio` |
| Fechas | ISO 8601 | ISO 8601 |
| Tipos | nativos | texto |

Los campos derivados (`vigente_hasta`, margen) **no se exportan**: se calculan
solos, y si el usuario los editara su cambio se ignoraría en silencio.

**La exportación respeta el rol.** Pasa por `visible_para()`, igual que las
vistas: un usuario *cliente* descarga un archivo sin proveedor, sin costo y
sin documentos internos. Sin esto, el botón de descarga sería una puerta
trasera a lo que la vista oculta.

### Autenticación

La app exige sesión; sin perfil asignado, no se ve nada.

```sh
# crear un usuario de equipo
uv run python manage.py shell -c "
from django.contrib.auth.models import User
from operacion.models import Perfil, Empresa, Rol
u = User.objects.create_user('ops@equipo.example', password='cambiar')
Perfil.objects.create(usuario=u, codigo='EQUIPO', nombre='Operaciones', rol=Rol.EQUIPO)
"
```

Entra en http://127.0.0.1:8000/operacion/entrar/ (no en `/admin/`, que
rechaza a usuarios que no sean *staff*).

### `ingest` — cargador genérico

Para archivos sueltos cuyo esquema no conoces: detecta columnas, tipos y
errores, y los guarda en `Dataset` / `Record` con un `JSONField`.

```sh
uv run python manage.py runserver   # luego abre http://127.0.0.1:8000/subir/
```

## Servidor MCP

Expone los viajes, el catálogo de tarifas y el análisis de márgenes a Claude,
con la misma separación de roles que la web.

### Puesta en marcha

```sh
uv run python -m mcp_sunfast login     # 1. iniciar sesión (una vez)
claude                                 # 2. arrancar Claude Code aquí
```

El comando de login pide usuario y contraseña, y guarda un **token firmado**
en `~/.sunfast/sesion.json` con permisos `0600`. Dura **12 horas**.

Sin sesión válida, el servidor MCP **no arranca**: el proceso termina con un
mensaje claro en vez de servir herramientas que no pueden funcionar.

```sh
uv run python -m mcp_sunfast estado    # ver la sesión activa
uv run python -m mcp_sunfast salir     # cerrarla
```

### Por qué el login es un comando previo y no una herramienta

Es la decisión de diseño principal, y conviene tenerla clara.

Un `iniciar_sesion(usuario, contrasena)` como herramienta MCP **no sería una
barrera**: la contraseña quedaría escrita en el historial de la conversación,
y cualquier texto malicioso que llegara al modelo podría invocarla igual que
cualquier otra herramienta. Además, "autenticado" sería un estado global que
el modelo podría intentar tocar.

Aquí la credencial se escribe en un archivo que **el modelo nunca ve**, y la
comprobación ocurre **antes de que exista conversación**. La especificación de
MCP coincide: con transporte *stdio* las credenciales se toman del entorno,
no de OAuth (que aplica a HTTP).

El token además:
- Va firmado con `SECRET_KEY`: alterarlo lo invalida.
- **Se revoca solo** si el usuario cambia su contraseña (lleva dentro una
  huella de su sesión de autenticación).
- Caduca a las 12 horas.

### Herramientas

| Herramienta | Qué hace | ¿Cliente? |
|---|---|---|
| `quien_soy` | Identidad y permisos de la sesión | sí |
| `buscar_viajes` | Busca por empresa, estado, ruta o folio | solo lo suyo |
| `obtener_viaje` | Detalle de un viaje con sus documentos | solo lo suyo |
| `analizar_margenes` | Viajes por debajo del margen objetivo | no |
| `listar_catalogo` | Tarifas de proveedor con su vigencia | no |
| `rutas_problematicas` | Rutas sin tarifa en el catálogo | no |
| `crear_viaje` | Crea un viaje | sí (sin costos) |
| `actualizar_viaje` | Modifica campos de un viaje | sí (sin costos) |

**No existe `borrar_viaje`.** Borrar es irreversible y un despiste del modelo
no debería poder destruir datos; para eso están la web y el comando de
importación, donde tú ves el diff antes.

### Conectar con Claude.ai (servidor remoto)

Claude.ai **no puede** conectarse a un servidor local: conecta desde su nube
(IPs `160.79.104.0/21`) y exige HTTPS público en el puerto **443**. Hace falta
un túnel.

El modo remoto vive en `mcp_sunfast/server_http.py` y usa **Streamable HTTP**
con autenticación por cabecera `Authorization: Bearer`. Cada usuario tiene su
propio token, así que el aislamiento por rol se mantiene igual que en local.

#### 1. Crear un token para el usuario

```sh
uv run python manage.py mcp_tokens crear \
    --usuario ops@equipo.example \
    --etiqueta "Claude.ai de Operaciones"
```

Imprime el token **una sola vez** (`sfk_...`). Se guarda solo su hash: si se
pierde, hay que crear otro. Otros comandos:

```sh
uv run python manage.py mcp_tokens listar      # ver tokens y su último uso
uv run python manage.py mcp_tokens revocar 4   # cortar el acceso al instante
```

#### 2. Levantar el servidor y el túnel

`cloudflared` ya está en `bin/cloudflared` (binario oficial de Cloudflare,
Team ID `68WVV388M8`). La primera vez hay que autenticarlo — **esto requiere
tu navegador**:

```sh
./bin/cloudflared tunnel login
```

Para una prueba rápida, un túnel temporal (la URL cambia en cada arranque):

```sh
# terminal 1: el servidor
uv run python -m mcp_sunfast.servir_http 8080

# terminal 2: el túnel
./bin/cloudflared tunnel --url http://127.0.0.1:8080
```

Para una URL fija, crear el túnel con nombre una vez:

```sh
./bin/cloudflared tunnel login
./bin/cloudflared tunnel create sunfast
./bin/cloudflared tunnel route dns sunfast mcp.tudominio.com

# luego, cada vez:
uv run python -m mcp_sunfast.servir_http 8080 &
./bin/cloudflared tunnel run --url http://127.0.0.1:8080 sunfast
```

> **Aviso.** Mientras el túnel esté arriba, el servidor es accesible desde
> internet. La única protección es el token. Ciérralo con Ctrl-C al terminar,
> y revoca el token si sospechas que se filtró.

#### 3. Añadirlo en Claude.ai

En **Ajustes → Conectores → Añadir conector personalizado**, con la URL del
túnel más `/mcp`:

```
https://mcp.tudominio.com/mcp
```

Como método de acceso, elige **API key** (Claude lo llama *token estático*) y
pega el `sfk_...`. Disponible en todos los planes; los usuarios del plan Free
tienen un límite de un conector.

Se activa por conversación con el botón **+** → **Conectores**.

#### Comprobar que responde

```sh
curl https://mcp.tudominio.com/mcp \
  -H "Authorization: Bearer sfk_..." \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Sin el token, la respuesta debe ser **401**. La ruta `/salud` no exige
autenticación y no devuelve datos.

### Aislamiento por rol

El MCP aplica la **misma** barrera que la web: `Viaje.objects.visible_para()`.
Es la misma función, no una copia — así no pueden divergir con el tiempo.

| | Equipo | Cliente |
|---|---|---|
| Viajes visibles | todos | solo los de su empresa |
| `proveedor` / `costo_proveedor` | sí | no |
| Márgenes y utilidad | sí | no |
| Documentos internos | sí | no |
| Crear viaje para otra empresa | sí | no |
| Fijar costo de proveedor | sí | no |

La identidad se pasa **por parámetro** a cada herramienta, no se lee de un
estado global: añadir una herramienta nueva obliga a decidir qué hace con el
rol, en vez de heredar permisos por descuido.

## Pruebas

```sh
uv run python manage.py test          # 159 pruebas en total
uv run python manage.py test operacion -v 2
uv run python manage.py test mcp_sunfast -v 2
```

## Notas

- `.venv/` y `db.sqlite3` están en `.gitignore`. Si clonas el repo, recrea
  el entorno con `uv sync`.
- El margen objetivo vive en `settings.MARGEN_OBJETIVO`, configurable con la
  variable de entorno `MARGEN_OBJETIVO` (por defecto `0.12`).
- Antes de desplegar: mueve `SECRET_KEY` a una variable de entorno, pon
  `DEBUG = False` y configura `ALLOWED_HOSTS`.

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

## Pruebas

```sh
uv run python manage.py test          # 69 pruebas
uv run python manage.py test operacion -v 2
```

## Notas

- `.venv/` y `db.sqlite3` están en `.gitignore`. Si clonas el repo, recrea
  el entorno con `uv sync`.
- El margen objetivo vive en `settings.MARGEN_OBJETIVO`, configurable con la
  variable de entorno `MARGEN_OBJETIVO` (por defecto `0.12`).
- Antes de desplegar: mueve `SECRET_KEY` a una variable de entorno, pon
  `DEBUG = False` y configura `ALLOWED_HOSTS`.

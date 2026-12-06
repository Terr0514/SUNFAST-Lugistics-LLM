"""Sesión del MCP: login previo y token firmado.

Cómo funciona
=============

El usuario ejecuta ``python -m mcp_sunfast login`` **una vez**, antes de
arrancar Claude. Ese comando:

1. Pide usuario y contraseña por terminal (sin eco).
2. Autentica contra el sistema de usuarios de Django.
3. Escribe un **token firmado** en ``~/.sunfast/sesion.json``, con permisos
   de solo lectura para el dueño y caducidad.

Después, el servidor MCP lee ese token al arrancar y resuelve con él la
identidad del usuario.

Por qué no es un tool de login
==============================

Un ``iniciar_sesion(usuario, contrasena)`` como herramienta MCP **no sería una
barrera**: la contraseña viajaría en el historial de la conversación, y
cualquier prompt inyectado podría invocarlo igual que otra herramienta
cualquiera. Aquí la credencial se escribe en un archivo que el modelo nunca
ve, y el servidor **no arranca** sin una sesión válida. La autenticación
ocurre antes de que exista conversación.

La especificación de MCP es explícita en esto: con transporte *stdio* las
credenciales se toman del entorno, no de OAuth (que aplica a HTTP).
"""

from __future__ import annotations

import getpass
import json
import os
import stat
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.core import signing
from django.utils import timezone

# Nombre del archivo donde se guarda la sesión.
ARCHIVO_SESION = Path(
    os.environ.get("SUNFAST_SESION", Path.home() / ".sunfast" / "sesion.json")
)

# Cuánto dura una sesión. Corto a propósito: si el archivo se filtra, el daño
# está acotado en el tiempo.
DURACION = timedelta(hours=12)

# Sal para que un token de este propósito no sirva para otro.
SAL = "mcp-sunfast-sesion"


class SinSesion(Exception):
    """No hay sesión válida. El servidor MCP no debe arrancar."""


@dataclass(frozen=True)
class Sesion:
    """Identidad autenticada, ya resuelta."""

    usuario: User
    creada: str

    @property
    def perfil(self):
        return getattr(self.usuario, "perfil", None)

    @property
    def es_equipo(self) -> bool:
        perfil = self.perfil
        return perfil is not None and perfil.es_equipo

    @property
    def nombre_visible(self) -> str:
        perfil = self.perfil
        return perfil.nombre if perfil else self.usuario.username

    def resumen(self) -> dict:
        perfil = self.perfil
        return {
            "usuario": self.usuario.username,
            "nombre": self.nombre_visible,
            "rol": perfil.get_rol_display() if perfil else "sin perfil",
            "empresa": perfil.empresa.nombre if perfil and perfil.empresa else None,
            "puede_ver_costos": self.es_equipo,
        }


# ------------------------------------------------------------------ token


def _firma_del_usuario(usuario: User) -> str:
    """Huella que cambia si el usuario cambia su contraseña.

    Va dentro del token: al cambiar la contraseña, los tokens emitidos antes
    dejan de validar solos, sin necesidad de llevar una lista de revocados.
    """
    return usuario.get_session_auth_hash()


def _cargar_para_firmar(usuario: User) -> str:
    return json.dumps(
        {"uid": usuario.pk, "huella": _firma_del_usuario(usuario)},
        separators=(",", ":"),
        sort_keys=True,
    )


def crear_token(usuario: User) -> str:
    """Token firmado con la SECRET_KEY y caducidad incorporada."""
    firmante = signing.TimestampSigner(salt=SAL, key=settings.SECRET_KEY)
    return firmante.sign(_cargar_para_firmar(usuario))


def resolver_token(token: str) -> Sesion:
    """Valida el token y devuelve la sesión. Lanza SinSesion si no sirve."""
    firmante = signing.TimestampSigner(salt=SAL, key=settings.SECRET_KEY)
    try:
        crudo = firmante.unsign(token, max_age=int(DURACION.total_seconds()))
    except signing.SignatureExpired as exc:
        raise SinSesion(
            f"La sesión caducó (dura {DURACION.total_seconds() / 3600:.0f} h). "
            "Vuelve a entrar con: python -m mcp_sunfast login"
        ) from exc
    except signing.BadSignature as exc:
        raise SinSesion(
            "El token de sesión no es válido o fue alterado. "
            "Vuelve a entrar con: python -m mcp_sunfast login"
        ) from exc

    try:
        datos = json.loads(crudo)
    except json.JSONDecodeError as exc:
        raise SinSesion("El token de sesión está corrupto.") from exc

    usuario = User.objects.filter(pk=datos.get("uid"), is_active=True).first()
    if usuario is None:
        raise SinSesion("El usuario de la sesión ya no existe o está desactivado.")

    # Si la contraseña cambió, la huella ya no coincide: sesión revocada.
    if datos.get("huella") != _firma_del_usuario(usuario):
        raise SinSesion(
            "La contraseña cambió desde que se creó la sesión. "
            "Vuelve a entrar con: python -m mcp_sunfast login"
        )

    return Sesion(usuario=usuario, creada=timezone.now().isoformat())


# ------------------------------------------------------------------ archivo


def guardar(token: str) -> Path:
    """Escribe el token con permisos 0600 (solo el dueño puede leerlo)."""
    ARCHIVO_SESION.parent.mkdir(parents=True, exist_ok=True)
    # Se crea con permisos restrictivos *antes* de escribir nada, para que
    # no haya ni un instante en que el archivo sea legible por otros.
    descriptor = os.open(
        ARCHIVO_SESION, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR
    )
    with os.fdopen(descriptor, "w") as fh:
        json.dump({"token": token, "creada": timezone.now().isoformat()}, fh)
    return ARCHIVO_SESION


def borrar() -> bool:
    """Elimina la sesión guardada. Devuelve True si existía."""
    if ARCHIVO_SESION.exists():
        ARCHIVO_SESION.unlink()
        return True
    return False


def token_guardado() -> str | None:
    """Lee el token del archivo, o de ``SUNFAST_TOKEN`` si está definida.

    La variable de entorno permite inyectar el token sin tocar disco (útil
    en contenedores); el archivo es la vía normal en local.
    """
    del_entorno = os.environ.get("SUNFAST_TOKEN")
    if del_entorno:
        return del_entorno.strip()

    if not ARCHIVO_SESION.exists():
        return None
    try:
        return json.loads(ARCHIVO_SESION.read_text()).get("token")
    except (json.JSONDecodeError, OSError):
        return None


def abrir_sesion() -> Sesion:
    """Punto de entrada del servidor: exige una sesión válida.

    Lanza SinSesion si no hay token o no sirve. El servidor MCP llama a esto
    al arrancar y no continúa si falla.
    """
    token = token_guardado()
    if not token:
        raise SinSesion(
            "No hay ninguna sesión iniciada.\n"
            "Entra primero con:  python -m mcp_sunfast login"
        )
    return resolver_token(token)


# ------------------------------------------------------------------- login


def iniciar_sesion(usuario: str | None = None, contrasena: str | None = None) -> Sesion:
    """Autentica y guarda la sesión.

    Si no se pasan credenciales, se piden por terminal. La contraseña no se
    escribe en pantalla ni se guarda en ningún sitio: solo se usa para
    autenticar una vez.
    """
    usuario = usuario or input("Usuario: ").strip()
    contrasena = contrasena or getpass.getpass("Contraseña: ")

    autenticado = authenticate(username=usuario, password=contrasena)
    if autenticado is None:
        # Un solo mensaje para usuario inexistente y contraseña mala: no se
        # revela cuál de los dos falló.
        raise SinSesion("Usuario o contraseña incorrectos.")

    if not autenticado.is_active:
        raise SinSesion("La cuenta está desactivada.")

    sesion = Sesion(usuario=autenticado, creada=timezone.now().isoformat())
    if sesion.perfil is None:
        raise SinSesion(
            "Tu usuario no tiene un perfil asignado, así que no hay datos que "
            "pueda consultar. Pide que te asignen uno."
        )

    guardar(crear_token(autenticado))
    return sesion

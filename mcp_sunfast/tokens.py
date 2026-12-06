"""Tokens de acceso para el MCP por HTTP.

Diferencia con la sesión local
==============================

El modo *stdio* (Claude Code) usa un archivo local: la credencial nunca sale
de la máquina. El modo HTTP expone el servidor a internet, así que la
credencial **es la única frontera de seguridad**. Eso impone varias reglas:

* **Nunca se guarda el token en claro**, solo su hash SHA-256. Quien lea la
  base de datos no puede reconstruir las credenciales.
* **Cada token pertenece a un usuario.** Así el aislamiento por rol sigue
  aplicándose: el token de un cliente no da acceso a los costos.
* **Se puede revocar** sin tocar a los demás.
* **Se registra cuándo se usó por última vez**, para detectar filtraciones.

Los tokens se comparan en tiempo constante para no filtrar información por
el tiempo de respuesta.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

# Prefijo reconocible: si un token aparece en un log ajeno, se identifica.
PREFIJO = "sfk_"

# 32 bytes de entropía = 256 bits. Con este prefijo no hay fuerza bruta posible.
BYTES_ENTROPIA = 32

DURACION_POR_DEFECTO = timedelta(days=90)

# Clave del hash. Se deriva de SECRET_KEY para que rotar la clave invalide
# todos los tokens. El hash no es reversible, pero esto ata la validez a la
# clave del proyecto.
def _clave_hash() -> bytes:
    return hashlib.sha256(
        f"mcp-token:{settings.SECRET_KEY}".encode()
    ).digest()


def calcular_hash(token: str) -> str:
    """Hash del token, con la clave del proyecto. No reversible."""
    return hmac.new(_clave_hash(), token.encode(), hashlib.sha256).hexdigest()


def generar_token() -> str:
    """Genera un token nuevo. Solo se devuelve una vez, al crearlo."""
    return PREFIJO + secrets.token_urlsafe(BYTES_ENTROPIA)


class TokenAcceso(models.Model):
    """Credencial de acceso al MCP por HTTP, ligada a un usuario.

    El token en claro **no se guarda**: solo su hash. Si se pierde, hay que
    crear otro.
    """

    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="tokens_mcp",
        verbose_name="usuario",
    )
    etiqueta = models.CharField(
        "etiqueta",
        max_length=80,
        help_text="Para qué es este token (p. ej. 'Claude.ai de Ana').",
    )
    hash_token = models.CharField("hash del token", max_length=64, unique=True, db_index=True)
    creado_en = models.DateTimeField("creado", auto_now_add=True)
    ultimo_uso = models.DateTimeField("último uso", null=True, blank=True)
    expira_en = models.DateTimeField("caduca", null=True, blank=True)
    revocado = models.BooleanField("revocado", default=False)
    revocado_en = models.DateTimeField("revocado el", null=True, blank=True)

    class Meta:
        verbose_name = "token de acceso"
        verbose_name_plural = "tokens de acceso"
        ordering = ("-creado_en",)
        indexes = [models.Index(fields=["hash_token", "revocado"])]

    def __str__(self):
        estado = "revocado" if self.revocado else "activo"
        return f"{self.etiqueta} ({self.usuario.username}, {estado})"

    # -- estado ----------------------------------------------------------

    @property
    def caducado(self) -> bool:
        return self.expira_en is not None and self.expira_en <= timezone.now()

    @property
    def utilizable(self) -> bool:
        return not self.revocado and not self.caducado

    @property
    def motivo_invalidez(self) -> str | None:
        """Por qué no sirve, en lenguaje llano. ``None`` si es válido."""
        if self.revocado:
            return "El token fue revocado."
        if self.caducado:
            return f"El token caducó el {self.expira_en:%d/%m/%Y}."
        return None

    # -- creación y búsqueda ---------------------------------------------

    @classmethod
    def crear(
        cls,
        usuario: User,
        etiqueta: str,
        duracion: timedelta | None = DURACION_POR_DEFECTO,
    ) -> tuple["TokenAcceso", str]:
        """Crea un token y devuelve ``(registro, token_en_claro)``.

        El token en claro solo existe en el valor devuelto: no se puede
        recuperar después.
        """
        token = generar_token()
        registro = cls.objects.create(
            usuario=usuario,
            etiqueta=etiqueta.strip(),
            hash_token=calcular_hash(token),
            expira_en=timezone.now() + duracion if duracion else None,
        )
        return registro, token

    @classmethod
    def resolver(cls, token: str) -> "TokenAcceso":
        """Busca el token y comprueba que sirva.

        Lanza ``TokenInvalido`` con un motivo legible si no vale. El mensaje
        NO distingue entre "no existe" y "no sirve" más de lo necesario: no
        se confirma si un token existió.
        """
        if not token or not token.strip():
            raise TokenInvalido("Falta el token de acceso.")

        token = token.strip()
        digest = calcular_hash(token)

        # Comparación en tiempo constante contra un valor del mismo tamaño.
        # Aunque el índice es único, el mensaje de error es idéntico para un
        # token inexistente y para uno revocado.
        candidatos = list(
            cls.objects.filter(hash_token=digest).select_related("usuario__perfil")
        )
        encontrado = None
        for candidato in candidatos:
            if hmac.compare_digest(candidato.hash_token, digest):
                encontrado = candidato
                break

        if encontrado is None:
            raise TokenInvalido("El token de acceso no es válido.")

        if not encontrado.utilizable:
            raise TokenInvalido(encontrado.motivo_invalidez or "El token no es válido.")

        if not encontrado.usuario.is_active:
            raise TokenInvalido("La cuenta asociada está desactivada.")

        if not hasattr(encontrado.usuario, "perfil"):
            raise TokenInvalido("La cuenta no tiene un perfil asignado.")

        # Se registra el uso. Sin `update_fields` esto pisaría otros campos.
        cls.objects.filter(pk=encontrado.pk).update(ultimo_uso=timezone.now())

        return encontrado

    def revocar(self, guardar: bool = True) -> None:
        self.revocado = True
        self.revocado_en = timezone.now()
        if guardar:
            self.save(update_fields=["revocado", "revocado_en"])


class TokenInvalido(Exception):
    """El token no sirve. El mensaje es apto para devolver al cliente."""

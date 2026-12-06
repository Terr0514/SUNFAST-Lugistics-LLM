"""Gestión de tokens de acceso al MCP por HTTP.

    python manage.py mcp_tokens crear --usuario ana@uno.example --etiqueta "Claude.ai"
    python manage.py mcp_tokens listar
    python manage.py mcp_tokens revocar <id>
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from mcp_sunfast.tokens import DURACION_POR_DEFECTO, TokenAcceso


class Command(BaseCommand):
    help = "Crea, lista y revoca tokens de acceso al MCP por HTTP."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="accion", required=True)

        crear = sub.add_parser("crear", help="Crea un token nuevo.")
        crear.add_argument("--usuario", required=True, help="Nombre de usuario.")
        crear.add_argument(
            "--etiqueta",
            required=True,
            help="Para qué es el token (p. ej. 'Claude.ai de Ana').",
        )
        crear.add_argument(
            "--dias",
            type=int,
            default=DURACION_POR_DEFECTO.days,
            help=f"Días de validez (por defecto {DURACION_POR_DEFECTO.days}). 0 = sin caducidad.",
        )

        sub.add_parser("listar", help="Lista los tokens existentes.")

        revocar = sub.add_parser("revocar", help="Revoca un token.")
        revocar.add_argument("id", type=int, help="Identificador del token.")

    def handle(self, *args, **opciones):
        accion = opciones["accion"]
        if accion == "crear":
            return self._crear(opciones)
        if accion == "listar":
            return self._listar()
        if accion == "revocar":
            return self._revocar(opciones["id"])

    # ------------------------------------------------------------------

    def _crear(self, opciones):
        usuario = User.objects.filter(username=opciones["usuario"]).first()
        if usuario is None:
            raise CommandError(f"No existe el usuario '{opciones['usuario']}'.")

        if not hasattr(usuario, "perfil"):
            raise CommandError(
                f"El usuario '{usuario.username}' no tiene perfil asignado, "
                "así que el token no serviría para nada. Asígnale uno primero."
            )

        dias = opciones["dias"]
        duracion = timedelta(days=dias) if dias > 0 else None
        registro, token = TokenAcceso.crear(usuario, opciones["etiqueta"], duracion)

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("  Token creado"))
        self.stdout.write("")
        self.stdout.write(f"    Usuario : {usuario.username}")
        self.stdout.write(f"    Etiqueta: {registro.etiqueta}")
        self.stdout.write(
            f"    Caduca  : {registro.expira_en:%d/%m/%Y}" if registro.expira_en
            else "    Caduca  : nunca"
        )
        self.stdout.write("")
        self.stdout.write("  Copia este token AHORA. No se vuelve a mostrar:")
        self.stdout.write("")
        self.stdout.write(self.style.WARNING(f"    {token}"))
        self.stdout.write("")
        self.stdout.write(
            "  Se guarda solo su hash: si lo pierdes, hay que crear otro.\n"
        )

    def _listar(self):
        tokens = TokenAcceso.objects.select_related("usuario").all()
        if not tokens:
            self.stdout.write("\n  No hay ningún token creado.\n")
            return

        self.stdout.write("")
        self.stdout.write(
            f"  {'ID':<5} {'USUARIO':<24} {'ETIQUETA':<26} {'ESTADO':<10} ÚLTIMO USO"
        )
        self.stdout.write("  " + "-" * 88)

        ahora = timezone.now()
        for t in tokens:
            if t.revocado:
                estado = "revocado"
            elif t.caducado:
                estado = "caducado"
            else:
                estado = "activo"
            uso = (
                f"{(ahora - t.ultimo_uso).days} días" if t.ultimo_uso else "nunca"
            )
            self.stdout.write(
                f"  {t.pk:<5} {t.usuario.username:<24} {t.etiqueta[:25]:<26} "
                f"{estado:<10} {uso}"
            )
        self.stdout.write("")

    def _revocar(self, pk: int):
        registro = TokenAcceso.objects.filter(pk=pk).first()
        if registro is None:
            raise CommandError(f"No existe el token {pk}.")

        if registro.revocado:
            self.stdout.write(self.style.WARNING(f"\n  El token {pk} ya estaba revocado.\n"))
            return

        registro.revocar()
        self.stdout.write(
            self.style.SUCCESS(
                f"\n  Token {pk} revocado ({registro.etiqueta}, "
                f"{registro.usuario.username}).\n"
            )
        )

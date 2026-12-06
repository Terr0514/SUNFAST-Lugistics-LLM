"""Crea los usuarios y perfiles de ejemplo a partir de datos/dominio.json.

    python manage.py crear_perfiles
    python manage.py crear_perfiles --contrasena "la-que-sea"

El JSON de dominio trae los usuarios (email, nombre, rol) pero **no**
contraseñas: esas no deben estar en el repositorio. Este comando crea las
cuentas de Django y sus perfiles, y asigna una contraseña que se pasa por
parámetro o se genera al azar y se imprime una sola vez.

Es idempotente: si un usuario ya existe, no lo duplica ni le cambia la
contraseña.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from operacion.models import Empresa, Perfil, Rol

RUTA_POR_DEFECTO = Path("datos/dominio.json")


class Command(BaseCommand):
    help = "Crea usuarios y perfiles a partir del JSON de dominio."

    def add_arguments(self, parser):
        parser.add_argument(
            "ruta",
            nargs="?",
            default=str(RUTA_POR_DEFECTO),
            help=f"Archivo JSON de dominio (por defecto {RUTA_POR_DEFECTO}).",
        )
        parser.add_argument(
            "--contrasena",
            help=(
                "Contraseña para todas las cuentas nuevas. Si se omite, se "
                "genera una distinta por usuario y se imprime."
            ),
        )

    def handle(self, *args, **opciones):
        ruta = Path(opciones["ruta"])
        if not ruta.exists():
            raise CommandError(f"No existe el archivo: {ruta}")

        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"JSON inválido: {exc}") from exc

        usuarios = datos.get("usuarios")
        if not usuarios:
            raise CommandError("El archivo no contiene la clave 'usuarios'.")

        contrasena_fija = opciones.get("contrasena")
        credenciales: list[tuple[str, str, str]] = []

        with transaction.atomic():
            for u in usuarios:
                email = (u.get("email") or "").strip()
                if not email:
                    self.stderr.write("  Usuario sin email; se omite.")
                    continue

                if User.objects.filter(username=email).exists():
                    self.stdout.write(f"  Ya existe: {email}")
                    continue

                # El rol del JSON se traduce al del modelo; cualquier cosa
                # que no sea 'equipo' se trata como cliente.
                es_equipo = (u.get("rol") or "").strip().lower() == "equipo"
                rol = Rol.EQUIPO if es_equipo else Rol.CLIENTE

                empresa = None
                if u.get("empresa"):
                    empresa, _ = Empresa.objects.get_or_create(nombre=u["empresa"])

                contrasena = contrasena_fija or secrets.token_urlsafe(12)

                usuario = User.objects.create_user(
                    username=email, email=email, password=contrasena
                )
                Perfil.objects.create(
                    usuario=usuario,
                    codigo=(u.get("codigo") or email).strip(),
                    nombre=(u.get("nombre") or email).strip(),
                    empresa=empresa,
                    rol=rol,
                )

                credenciales.append((email, rol.label, contrasena))
                self.stdout.write(
                    self.style.SUCCESS(f"  Creado: {email} ({rol.label})")
                )

        if not credenciales:
            self.stdout.write("\n  No había nada que crear.\n")
            return

        self.stdout.write("")
        self.stdout.write(
            self.style.WARNING("  Contraseñas (no se vuelven a mostrar):")
        )
        self.stdout.write("")
        for email, rol, contrasena in credenciales:
            self.stdout.write(f"    {email:26} {rol:8} {contrasena}")
        self.stdout.write("")
        self.stdout.write("  Cámbialas tras el primer acceso.\n")

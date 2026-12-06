"""Importa el JSON de dominio al modelo relacional.

    uv run python manage.py importar_dominio datos.json
    uv run python manage.py importar_dominio datos.json --limpiar

Es idempotente: volver a correrlo sobre el mismo archivo actualiza en lugar de
duplicar. ``--limpiar`` borra los viajes y costos antes de importar.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from operacion.models import (
    CostoProveedor,
    Documento,
    Empresa,
    EstadoViaje,
    Proveedor,
    Viaje,
)


def _a_decimal(valor) -> Decimal | None:
    if valor is None:
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None


def _a_fecha(valor) -> date | None:
    return date.fromisoformat(valor) if valor else None


# El JSON trae los estados en español con espacios; los mapeamos a las claves
# del modelo. Sin esto, un cambio de redacción en el archivo rompería callado.
ESTADOS = {
    "por confirmar": EstadoViaje.POR_CONFIRMAR,
    "en tránsito": EstadoViaje.EN_TRANSITO,
    "en transito": EstadoViaje.EN_TRANSITO,
    "entregado": EstadoViaje.ENTREGADO,
    "facturado": EstadoViaje.FACTURADO,
    "cancelado": EstadoViaje.POR_CONFIRMAR,
}


class Command(BaseCommand):
    help = "Importa un JSON de dominio (usuarios, viajes, costos_proveedor)."

    def add_arguments(self, parser):
        parser.add_argument("ruta", help="Archivo JSON a importar.")
        parser.add_argument(
            "--limpiar",
            action="store_true",
            help="Borra viajes, documentos y costos antes de importar.",
        )
        parser.add_argument(
            "--seco",
            action="store_true",
            help="Valida y reporta sin escribir en la base de datos.",
        )

    def handle(self, *args, **opciones):
        ruta = opciones["ruta"]
        try:
            with open(ruta, encoding="utf-8") as fh:
                datos = json.load(fh)
        except FileNotFoundError:
            raise CommandError(f"No existe el archivo: {ruta}") from None
        except json.JSONDecodeError as exc:
            raise CommandError(f"JSON inválido: {exc}") from None

        for clave in ("viajes", "costos_proveedor"):
            if clave not in datos:
                raise CommandError(f"Falta la clave obligatoria '{clave}'.")

        hoy = _a_fecha(datos.get("hoy"))
        if hoy:
            self.stdout.write(f"Fecha de referencia del archivo: {hoy}")

        seco = opciones["seco"]
        with transaction.atomic():
            if opciones["limpiar"]:
                self._limpiar()

            creados = self._importar(datos)

            if seco:
                # Deshace todo: el modo --seco solo quería el informe.
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("\nModo --seco: nada se guardó."))

        self._resumen(creados)

    # ------------------------------------------------------------------

    def _limpiar(self):
        documentos = Documento.objects.count()
        viajes = Viaje.objects.count()
        costos = CostoProveedor.objects.count()
        # El orden importa: los documentos apuntan a los viajes.
        Documento.objects.all().delete()
        Viaje.objects.all().delete()
        CostoProveedor.objects.all().delete()
        self.stdout.write(
            self.style.WARNING(
                f"Limpiados: {viajes} viajes, {documentos} documentos, "
                f"{costos} costos."
            )
        )

    def _importar(self, datos: dict) -> dict:
        creados = {
            "empresas": 0,
            "proveedores": 0,
            "viajes": 0,
            "viajes_actualizados": 0,
            "documentos": 0,
            "costos": 0,
            "costos_existentes": 0,
        }

        # --- viajes y documentos -------------------------------------
        for v in datos["viajes"]:
            nombre_empresa = v.get("empresa")
            if not nombre_empresa:
                self.stderr.write(
                    self.style.WARNING(f"Viaje {v.get('folio')} sin empresa; se omite.")
                )
                continue

            empresa, nueva = Empresa.objects.get_or_create(nombre=nombre_empresa)
            creados["empresas"] += int(nueva)

            interno = v.get("interno") or {}
            nombre_proveedor = interno.get("proveedor")
            proveedor = None
            if nombre_proveedor:
                proveedor, nuevo = Proveedor.objects.get_or_create(
                    nombre=nombre_proveedor
                )
                creados["proveedores"] += int(nuevo)

            estado_texto = (v.get("estado") or "").strip().lower()
            estado = ESTADOS.get(estado_texto)
            if estado is None:
                self.stderr.write(
                    self.style.WARNING(
                        f"Viaje {v.get('folio')}: estado desconocido "
                        f"'{v.get('estado')}'; se usa 'por_confirmar'."
                    )
                )
                estado = EstadoViaje.POR_CONFIRMAR

            valores = {
                "empresa": empresa,
                "estado": estado,
                "origen": v.get("origen", ""),
                "destino": v.get("destino", ""),
                "equipo": (v.get("equipo") or "").strip().lower(),
                "producto": v.get("producto", ""),
                "fecha_carga": _a_fecha(v.get("fecha_carga")),
                "fecha_entrega": _a_fecha(v.get("fecha_entrega")),
                "unidad": v.get("unidad"),
                "operador": v.get("operador"),
                "gps_url": v.get("gps_url"),
                "factura": v.get("factura"),
                "precio_cliente": _a_decimal(v.get("precio_cliente")),
                "proveedor": proveedor,
                "costo_proveedor": _a_decimal(interno.get("costo_proveedor")),
            }

            if valores["fecha_carga"] is None:
                self.stderr.write(
                    self.style.ERROR(
                        f"Viaje {v.get('folio')}: sin fecha_carga; se omite."
                    )
                )
                continue

            viaje, nuevo = Viaje.objects.update_or_create(
                folio=str(v["folio"]), defaults=valores
            )
            creados["viajes"] += int(nuevo)
            creados["viajes_actualizados"] += int(not nuevo)

            for doc in v.get("documentos") or []:
                _, doc_nuevo = Documento.objects.update_or_create(
                    viaje=viaje,
                    nombre=doc["nombre"],
                    defaults={
                        "url": doc.get("url", ""),
                        "interno": bool(doc.get("interno", False)),
                    },
                )
                creados["documentos"] += int(doc_nuevo)

        # --- catálogo de costos --------------------------------------
        for c in datos["costos_proveedor"]:
            nombre_proveedor = c.get("proveedor")
            if not nombre_proveedor:
                continue

            proveedor, nuevo = Proveedor.objects.get_or_create(nombre=nombre_proveedor)
            creados["proveedores"] += int(nuevo)

            fecha = _a_fecha(c.get("fecha"))
            if fecha is None:
                self.stderr.write(
                    self.style.WARNING(
                        f"Costo de {nombre_proveedor} sin fecha válida; se omite."
                    )
                )
                continue

            _, costo_nuevo = CostoProveedor.objects.update_or_create(
                origen=c.get("origen", ""),
                destino=c.get("destino", ""),
                equipo=(c.get("equipo") or "").strip().lower(),
                proveedor=proveedor,
                fecha=fecha,
                defaults={
                    "costo": _a_decimal(c.get("costo")),
                    "vigencia_dias": int(c.get("vigencia_dias") or 30),
                },
            )
            creados["costos"] += int(costo_nuevo)
            creados["costos_existentes"] += int(not costo_nuevo)

        return creados

    def _resumen(self, c: dict):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Importación terminada"))
        self.stdout.write(f"  Empresas nuevas   : {c['empresas']}")
        self.stdout.write(f"  Proveedores nuevos: {c['proveedores']}")
        self.stdout.write(f"  Viajes nuevos     : {c['viajes']}")
        self.stdout.write(f"  Viajes actualizados: {c['viajes_actualizados']}")
        self.stdout.write(f"  Documentos nuevos : {c['documentos']}")
        self.stdout.write(
            f"  Costos nuevos     : {c['costos']} "
            f"({c['costos_existentes']} ya existían)"
        )

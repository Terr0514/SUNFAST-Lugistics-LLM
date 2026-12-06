"""Análisis de márgenes y conciliación de costos.

La pregunta que responde este módulo: *dado un viaje, ¿el costo que se le
cargó coincide con la tarifa que su proveedor tenía publicada ese día?*

Las discrepancias son lo interesante — casi siempre señalan un error de
captura o una tarifa desactualizada, no una negociación.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings

from .models import CostoProveedor, Viaje

# Cómo se compara el costo declarado con la tarifa de catálogo.
EXACTO = "exacto"
DIFIERE = "difiere"
MAS_BARATA_DISPONIBLE = "mas_barata_disponible"
SIN_TARIFA_VIGENTE = "sin_tarifa_vigente"
SIN_RUTA_EN_CATALOGO = "sin_ruta_en_catalogo"
SIN_PROVEEDOR = "sin_proveedor"
SIN_COSTO = "sin_costo"


@dataclass
class Discrepancia:
    """Una diferencia entre lo declarado y lo que dice el catálogo."""

    tipo: str
    mensaje: str
    declarado: Decimal | None = None
    esperado: Decimal | None = None

    @property
    def diferencia(self) -> Decimal | None:
        if self.declarado is None or self.esperado is None:
            return None
        return self.declarado - self.esperado


def analizar_viaje(viaje: Viaje, hoy: date | None = None) -> list[Discrepancia]:
    """Revisa un viaje contra el catálogo de tarifas.

    ``hoy`` solo se usa para el mensaje de vigencia; la comparación de precios
    se hace siempre contra la fecha de carga.
    """
    hallazgos: list[Discrepancia] = []

    if viaje.costo_proveedor is None:
        return [
            Discrepancia(
                tipo=SIN_COSTO,
                mensaje="El viaje no tiene costo de proveedor registrado.",
            )
        ]

    if viaje.proveedor is None:
        return [
            Discrepancia(
                tipo=SIN_PROVEEDOR,
                mensaje="El viaje tiene costo pero no proveedor asignado.",
                declarado=viaje.costo_proveedor,
            )
        ]

    candidatas = CostoProveedor.para_ruta(viaje.origen, viaje.destino, viaje.equipo)

    if not candidatas.exists():
        return [
            Discrepancia(
                tipo=SIN_RUTA_EN_CATALOGO,
                mensaje=(
                    f"No hay ninguna tarifa para la ruta "
                    f"{viaje.origen} → {viaje.destino} [{viaje.equipo}]."
                ),
                declarado=viaje.costo_proveedor,
            )
        ]

    propias = [
        c
        for c in candidatas
        if c.proveedor_id == viaje.proveedor_id and c.vigente_en(viaje.fecha_carga)
    ]

    if not propias:
        vigentes = CostoProveedor.vigentes_en(
            viaje.fecha_carga, viaje.origen, viaje.destino, viaje.equipo
        )
        alternativas = ", ".join(
            f"{c.proveedor.nombre} ${c.costo:,}" for c in vigentes[:3]
        )
        return [
            Discrepancia(
                tipo=SIN_TARIFA_VIGENTE,
                mensaje=(
                    f"{viaje.proveedor.nombre} no tenía tarifa vigente para esta "
                    f"ruta el {viaje.fecha_carga}. "
                    + (
                        f"Alternativas vigentes: {alternativas}."
                        if alternativas
                        else "No había ninguna tarifa vigente ese día."
                    )
                ),
                declarado=viaje.costo_proveedor,
            )
        ]

    # La más reciente de las vigentes de ese proveedor es la aplicable.
    aplicable = max(propias, key=lambda c: c.fecha)

    if aplicable.costo == viaje.costo_proveedor:
        # Cuadra con su proveedor, pero eso no lo exime de la comprobación
        # de abajo: puede cuadrar y aun así haberse comprado caro.
        hallazgos.append(
            Discrepancia(
                tipo=EXACTO,
                mensaje=(
                    f"El costo coincide con la tarifa de "
                    f"{viaje.proveedor.nombre} del {aplicable.fecha}."
                ),
                declarado=viaje.costo_proveedor,
                esperado=aplicable.costo,
            )
        )
    else:
        diferencia = viaje.costo_proveedor - aplicable.costo
        signo = "por encima" if diferencia > 0 else "por debajo"
        hallazgos.append(
            Discrepancia(
                tipo=DIFIERE,
                mensaje=(
                    f"Costo declarado ${viaje.costo_proveedor:,}, pero la tarifa "
                    f"vigente de {viaje.proveedor.nombre} el {viaje.fecha_carga} "
                    f"era ${aplicable.costo:,} — {signo} en ${abs(diferencia):,}."
                ),
                declarado=viaje.costo_proveedor,
                esperado=aplicable.costo,
            )
        )

    # Además, ¿se eligió al proveedor más barato disponible ese día?
    barata = CostoProveedor.mejor_precio_para_ruta(
        viaje.fecha_carga, viaje.origen, viaje.destino, viaje.equipo
    )
    if barata and barata.proveedor_id != viaje.proveedor_id:
        ahorro = aplicable.costo - barata.costo
        if ahorro > 0:
            hallazgos.append(
                Discrepancia(
                    tipo=MAS_BARATA_DISPONIBLE,
                    mensaje=(
                        f"Había una opción más barata: {barata.proveedor.nombre} "
                        f"a ${barata.costo:,} (ahorro de ${ahorro:,})."
                    ),
                    declarado=aplicable.costo,
                    esperado=barata.costo,
                )
            )

    return hallazgos


@dataclass
class ResumenMargenes:
    total_viajes: int
    con_costo: int
    por_debajo: list[Viaje]
    sin_costo: list[Viaje]
    utilidad_total: Decimal
    umbral: Decimal


def resumen_margenes(queryset=None, umbral: Decimal | None = None) -> ResumenMargenes:
    """Panorama de márgenes sobre un conjunto de viajes."""
    umbral = umbral if umbral is not None else settings.MARGEN_OBJETIVO
    qs = queryset if queryset is not None else Viaje.objects.all()

    con_costo = [v for v in qs if v.costo_proveedor is not None]
    sin_costo = [v for v in qs if v.costo_proveedor is None]
    por_debajo = [v for v in con_costo if v.bajo_margen]

    return ResumenMargenes(
        total_viajes=len(list(qs)),
        con_costo=len(con_costo),
        por_debajo=por_debajo,
        sin_costo=sin_costo,
        utilidad_total=sum((v.utilidad or Decimal(0) for v in con_costo), Decimal(0)),
        umbral=umbral,
    )


def rutas_sin_tarifa() -> list[tuple[str, str, str]]:
    """Rutas usadas por algún viaje que no aparecen en el catálogo."""
    del_catalogo = set(
        CostoProveedor.objects.values_list("origen", "destino", "equipo").distinct()
    )
    usadas = set(
        Viaje.objects.values_list("origen", "destino", "equipo").distinct()
    )
    return sorted(usadas - del_catalogo)


def tarifas_vencidas(hoy: date | None = None) -> list[CostoProveedor]:
    """Tarifas del catálogo que ya no rigen.

    Se conservan a propósito: son el histórico de precios. Sirven para saber
    cuánto costaba algo en el pasado.
    """
    hoy = hoy or date.today()
    return list(CostoProveedor.objects.filter(vigente_hasta__lte=hoy))

"""Modelos del dominio de operación: viajes, costos y documentos.

Separación público / interno
============================

* **Público** — lo que ve la empresa cliente: folio, ruta, fechas, unidad,
  operador, precio y documentos no marcados como internos.
* **Interno** — proveedor, costo del proveedor y documentos con
  ``interno=True``. Nunca debe llegar a un usuario con rol *cliente*.

El filtrado vive en ``ViajeQuerySet.visible_para`` y no en las plantillas: así
el dato interno ni siquiera se carga desde la base de datos para un cliente.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

# ------------------------------------------------------------------ choices


class Rol(models.TextChoices):
    CLIENTE = "cliente", "Cliente"
    EQUIPO = "equipo", "Equipo"


class EstadoViaje(models.TextChoices):
    POR_CONFIRMAR = "por_confirmar", "Por confirmar"
    EN_TRANSITO = "en_transito", "En tránsito"
    ENTREGADO = "entregado", "Entregado"
    FACTURADO = "facturado", "Facturado"


class Equipo(models.TextChoices):
    SECO = "seco", "Seco"
    REFRIGERADO = "refrigerado", "Refrigerado"


# ------------------------------------------------------------------ catálogos


class Empresa(models.Model):
    """Empresa cliente. Agrupa usuarios y viajes."""

    nombre = models.CharField(max_length=160, unique=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "empresa"
        verbose_name_plural = "empresas"
        ordering = ("nombre",)

    def __str__(self):
        return self.nombre


class Proveedor(models.Model):
    """Transportista al que se le compra el servicio. Dato interno."""

    nombre = models.CharField(max_length=160, unique=True)

    class Meta:
        verbose_name = "proveedor"
        verbose_name_plural = "proveedores"
        ordering = ("nombre",)

    def __str__(self):
        return self.nombre


class Perfil(models.Model):
    """Datos extra del usuario de Django.

    Se usa OneToOne en lugar de un modelo de usuario propio para no tener que
    recrear la base de datos: cambiar ``AUTH_USER_MODEL`` a mitad de proyecto
    obliga a rehacer todas las migraciones.
    """

    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil"
    )
    codigo = models.CharField(max_length=64, unique=True)
    nombre = models.CharField(max_length=160)
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="perfiles",
        help_text="Vacío para el personal interno.",
    )
    rol = models.CharField(max_length=16, choices=Rol.choices, default=Rol.CLIENTE)

    class Meta:
        verbose_name = "perfil"
        verbose_name_plural = "perfiles"
        ordering = ("nombre",)

    def __str__(self):
        return f"{self.nombre} ({self.get_rol_display()})"

    def clean(self):
        # Un cliente sin empresa no vería nada; es casi seguro un error.
        if self.rol == Rol.CLIENTE and self.empresa is None:
            raise ValidationError(
                {"empresa": "Un usuario con rol cliente necesita una empresa."}
            )

    @property
    def es_equipo(self):
        return self.rol == Rol.EQUIPO

    @property
    def es_cliente(self):
        return self.rol == Rol.CLIENTE


# --------------------------------------------------------------------- viajes


#: Campos que un usuario con rol cliente nunca debe recibir.
CAMPOS_INTERNOS = ("proveedor_id", "costo_proveedor")

#: Campos que sí puede ver un cliente.
CAMPOS_PUBLICOS = (
    "id",
    "folio",
    "empresa_id",
    "estado",
    "origen",
    "destino",
    "equipo",
    "producto",
    "fecha_carga",
    "fecha_entrega",
    "unidad",
    "operador",
    "gps_url",
    "factura",
    "precio_cliente",
    "creado_en",
    "actualizado_en",
)


@dataclass(frozen=True)
class ViajePublico:
    """Vista de un viaje sin ningún dato interno.

    Existe porque ``Viaje`` tiene propiedades derivadas (``margen``,
    ``utilidad``) que se calculan desde el costo. Devolver el modelo a un
    cliente, aunque fuera con ``defer``, dejaría esos datos al alcance de
    cualquier plantilla. Este objeto solo puede contener campos públicos.
    """

    id: int
    folio: str
    empresa_id: int
    estado: str
    origen: str
    destino: str
    equipo: str
    producto: str
    fecha_carga: date
    fecha_entrega: date | None
    unidad: str | None
    operador: str | None
    gps_url: str | None
    factura: str | None
    precio_cliente: Decimal

    # Sin costo no hay margen que calcular. Se exponen como None para que las
    # plantillas puedan usarlos sin condicionales.
    @property
    def utilidad(self) -> None:
        return None

    @property
    def margen(self) -> None:
        return None

    @property
    def margen_pct(self) -> None:
        return None

    @property
    def bajo_margen(self) -> bool:
        return False

    @property
    def get_estado_display(self) -> str:
        return EstadoViaje(self.estado).label

    @property
    def get_equipo_display(self) -> str:
        return Equipo(self.equipo).label

    @classmethod
    def desde_fila(cls, fila: dict) -> "ViajePublico":
        campos = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in fila.items() if k in campos})


class ViajeQuerySet(models.QuerySet):
    """Consultas de viajes con la visibilidad ya aplicada."""

    def visible_para(self, user):
        """Viajes que ``user`` puede ver, ya recortados según su rol.

        * Equipo: ``Viaje`` con todos los campos.
        * Cliente: ``ViajePublico``, sin ningún dato interno.
        * Sin perfil: vacío.

        Ambos devuelven objetos con los mismos atributos públicos, así que un
        template funciona igual para los dos roles. Lo que cambia es qué hay
        detrás: para el cliente el costo nunca sale de SQLite, porque la
        consulta proyecta solo las columnas permitidas con ``values()``.
        """
        perfil = getattr(user, "perfil", None) if user.is_authenticated else None
        if perfil is None:
            return self.none()

        if perfil.es_equipo:
            return self.select_related("empresa")

        return [
            ViajePublico.desde_fila(fila)
            for fila in self.filter(empresa=perfil.empresa)
            .order_by("-fecha_carga", "-folio")
            .values(*CAMPOS_PUBLICOS)
        ]

    def por_debajo_del_margen(self, umbral: Decimal | None = None):
        """Viajes cuyo margen real queda por debajo del umbral.

        Solo tiene sentido para el equipo: necesita los costos.
        """
        umbral = umbral if umbral is not None else settings.MARGEN_OBJETIVO
        return (
            self.exclude(costo_proveedor__isnull=True)
            .annotate(
                margen_calculado=(
                    models.F("precio_cliente") - models.F("costo_proveedor")
                )
                / models.F("precio_cliente")
            )
            .filter(margen_calculado__lt=umbral)
        )


class Viaje(models.Model):
    """Un servicio de transporte.

    Los campos marcados como internos se documentan aparte porque su
    exposición es la decisión de seguridad principal del modelo.
    """

    folio = models.CharField(max_length=32, unique=True)

    # --- público ---------------------------------------------------------
    empresa = models.ForeignKey(
        Empresa, on_delete=models.PROTECT, related_name="viajes"
    )
    estado = models.CharField(
        max_length=20, choices=EstadoViaje.choices, default=EstadoViaje.POR_CONFIRMAR
    )
    origen = models.CharField(max_length=160)
    destino = models.CharField(max_length=160)
    equipo = models.CharField(max_length=16, choices=Equipo.choices)
    producto = models.CharField(max_length=160)
    fecha_carga = models.DateField()
    fecha_entrega = models.DateField(null=True, blank=True)
    unidad = models.CharField(max_length=32, null=True, blank=True)
    operador = models.CharField(max_length=120, null=True, blank=True)
    gps_url = models.URLField(null=True, blank=True)
    factura = models.CharField(max_length=32, null=True, blank=True)
    precio_cliente = models.DecimalField(max_digits=12, decimal_places=2)

    # --- interno: nunca visible para rol cliente -------------------------
    proveedor = models.ForeignKey(
        Proveedor,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="viajes",
        help_text="Interno. No se muestra al cliente.",
    )
    costo_proveedor = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Interno. No se muestra al cliente.",
    )

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    objects = ViajeQuerySet.as_manager()

    class Meta:
        verbose_name = "viaje"
        verbose_name_plural = "viajes"
        ordering = ("-fecha_carga", "-folio")
        indexes = [
            models.Index(fields=["empresa", "estado"]),
            # Búsqueda de tarifas por ruta y equipo.
            models.Index(fields=["origen", "destino", "equipo"]),
        ]
        constraints = [
            # O se declaran los dos campos internos, o ninguno.
            models.CheckConstraint(
                condition=(
                    models.Q(proveedor__isnull=True, costo_proveedor__isnull=True)
                    | models.Q(
                        proveedor__isnull=False, costo_proveedor__isnull=False
                    )
                ),
                name="viaje_interno_completo_o_vacio",
            ),
            # La entrega no puede ser anterior a la carga.
            models.CheckConstraint(
                condition=(
                    models.Q(fecha_entrega__isnull=True)
                    | models.Q(fecha_entrega__gte=models.F("fecha_carga"))
                ),
                name="viaje_entrega_posterior_a_carga",
            ),
            models.CheckConstraint(
                condition=models.Q(precio_cliente__gte=0),
                name="viaje_precio_no_negativo",
            ),
        ]

    def __str__(self):
        return f"{self.folio} · {self.origen} → {self.destino}"

    # -- derivados --------------------------------------------------------

    @property
    def utilidad(self) -> Decimal | None:
        """Ganancia bruta. ``None`` si falta el costo (dato interno)."""
        if self.costo_proveedor is None:
            return None
        return self.precio_cliente - self.costo_proveedor

    @property
    def margen(self) -> Decimal | None:
        """Margen como fracción (0.1467 = 14.67%). ``None`` si falta el costo."""
        if self.costo_proveedor is None or not self.precio_cliente:
            return None
        return (self.precio_cliente - self.costo_proveedor) / self.precio_cliente

    @property
    def margen_pct(self) -> Decimal | None:
        """Margen ya en tanto por ciento, redondeado a un decimal.

        Existe para las plantillas: no se puede multiplicar por 100 en una
        plantilla de Django sin trucos, y hacerlo con filtros de texto produce
        resultados incorrectos como 0.14% en lugar de 14.67%.
        """
        margen = self.margen
        if margen is None:
            return None
        return (margen * 100).quantize(Decimal("0.1"))

    @property
    def bajo_margen(self) -> bool:
        margen = self.margen
        return margen is not None and margen < settings.MARGEN_OBJETIVO

    @property
    def en_transito(self) -> bool:
        return self.estado == EstadoViaje.EN_TRANSITO


class Documento(models.Model):
    """Un archivo adjunto a un viaje."""

    viaje = models.ForeignKey(
        Viaje, on_delete=models.CASCADE, related_name="documentos"
    )
    nombre = models.CharField(max_length=255)
    url = models.URLField()
    interno = models.BooleanField(
        default=False,
        help_text="Si está marcado, el cliente no lo ve.",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "documento"
        verbose_name_plural = "documentos"
        ordering = ("nombre",)
        constraints = [
            models.UniqueConstraint(
                fields=["viaje", "nombre"], name="uniq_documento_por_viaje"
            )
        ]

    def __str__(self):
        return self.nombre

    @staticmethod
    def visibles_para(user) -> models.QuerySet:
        """Documentos que puede ver ``user``. Los internos solo para el equipo."""
        qs = Documento.objects.select_related("viaje")
        perfil = getattr(user, "perfil", None) if user.is_authenticated else None
        if perfil is None:
            return qs.none()
        if perfil.es_equipo:
            return qs
        return qs.filter(viaje__empresa=perfil.empresa, interno=False)


# --------------------------------------------------------------------- costos


class CostoProveedor(models.Model):
    """Tarifa de un proveedor para una ruta y equipo, con vigencia.

    Rige desde ``fecha`` durante ``vigencia_dias`` días: el intervalo es
    ``[fecha, fecha + vigencia_dias)``. Varias tarifas del mismo proveedor
    para la misma ruta son normales — es un histórico de precios.
    """

    origen = models.CharField(max_length=160)
    destino = models.CharField(max_length=160)
    equipo = models.CharField(max_length=16, choices=Equipo.choices)
    proveedor = models.ForeignKey(
        Proveedor, on_delete=models.CASCADE, related_name="costos"
    )
    costo = models.DecimalField(max_digits=12, decimal_places=2)
    fecha = models.DateField(help_text="Inicio de vigencia.")
    vigencia_dias = models.PositiveIntegerField(default=30)

    # Se guarda para poder filtrar y comparar en SQL. Derivarlo en Python
    # obligaría a traerse toda la tabla para descartar lo vencido.
    vigente_hasta = models.DateField(
        editable=False, help_text="Calculado: fecha + vigencia_dias."
    )

    class Meta:
        verbose_name = "costo de proveedor"
        verbose_name_plural = "costos de proveedor"
        ordering = ("origen", "destino", "equipo", "proveedor", "-fecha")
        indexes = [
            models.Index(fields=["origen", "destino", "equipo"]),
            models.Index(fields=["origen", "destino", "equipo", "vigente_hasta"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["origen", "destino", "equipo", "proveedor", "fecha"],
                name="uniq_costo_por_ruta_proveedor_fecha",
            ),
            models.CheckConstraint(
                condition=models.Q(vigencia_dias__gt=0),
                name="costo_vigencia_positiva",
            ),
        ]

    def __str__(self):
        return f"{self.proveedor} {self.origen}→{self.destino} ${self.costo:,}"

    def save(self, *args, **kwargs):
        # Mantiene el campo derivado en sincronía con sus dos fuentes.
        self.vigente_hasta = self.fecha + timedelta(days=self.vigencia_dias)
        super().save(*args, **kwargs)

    def vigente_en(self, fecha: date) -> bool:
        return self.fecha <= fecha < self.vigente_hasta

    @classmethod
    def para_ruta(cls, origen: str, destino: str, equipo: str):
        return cls.objects.filter(origen=origen, destino=destino, equipo=equipo)

    @classmethod
    def vigentes_en(cls, fecha: date, origen: str, destino: str, equipo: str):
        """Tarifas de una ruta que rigen en ``fecha``: [fecha, vigente_hasta)."""
        return cls.para_ruta(origen, destino, equipo).filter(
            fecha__lte=fecha, vigente_hasta__gt=fecha
        )

    @classmethod
    def mejor_precio_para_ruta(cls, fecha: date, origen, destino, equipo):
        """La tarifa vigente más barata. ``None`` si no hay ninguna."""
        return (
            cls.vigentes_en(fecha, origen, destino, equipo)
            .order_by("costo")
            .first()
        )

"""Modelos para la carga de archivos CSV/JSON a la base de datos local."""

from django.db import models


class Dataset(models.Model):
    """Un archivo cargado. Agrupa los registros que salieron de él."""

    class FileType(models.TextChoices):
        CSV = "csv", "CSV"
        JSON = "json", "JSON"

    class Status(models.TextChoices):
        READY = "ready", "Listo"
        FAILED = "failed", "Fallido"

    name = models.CharField("nombre", max_length=255)
    source_file = models.FileField("archivo", upload_to="datasets/%Y/%m/")
    file_type = models.CharField("tipo", max_length=8, choices=FileType.choices)
    status = models.CharField(
        "estado", max_length=8, choices=Status.choices, default=Status.READY
    )
    row_count = models.PositiveIntegerField("filas", default=0)
    columns = models.JSONField("columnas", default=list, blank=True)
    error_message = models.TextField("error", blank=True)
    created_at = models.DateTimeField("subido", auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "dataset"
        verbose_name_plural = "datasets"

    def __str__(self):
        return f"{self.name} ({self.row_count} filas)"


class Record(models.Model):
    """Una fila del archivo. `data` guarda las columnas tal cual venían."""

    dataset = models.ForeignKey(
        Dataset, related_name="records", on_delete=models.CASCADE
    )
    row_number = models.PositiveIntegerField("número de fila")
    data = models.JSONField()

    class Meta:
        ordering = ("row_number",)
        constraints = [
            models.UniqueConstraint(
                fields=["dataset", "row_number"], name="uniq_record_dataset_row"
            )
        ]
        verbose_name = "registro"
        verbose_name_plural = "registros"

    def __str__(self):
        return f"{self.dataset.name} #{self.row_number}"

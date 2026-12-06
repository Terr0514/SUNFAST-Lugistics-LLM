"""Formulario de subida de archivos."""

from django import forms

# 50 MB: por encima de esto conviene un comando de gestión, no una vista web.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
ALLOWED_EXTENSIONS = (".csv", ".json")


class UploadForm(forms.Form):
    archivo = forms.FileField(
        label="Archivo CSV o JSON",
        help_text="Formatos admitidos: .csv y .json (hasta 50 MB).",
        widget=forms.ClearableFileInput(
            attrs={"accept": ".csv,.json", "class": "file-input"}
        ),
    )
    nombre = forms.CharField(
        label="Nombre del dataset",
        max_length=255,
        required=False,
        help_text="Opcional. Si lo dejas vacío se usa el nombre del archivo.",
        widget=forms.TextInput(attrs={"placeholder": "Ej.: ventas_noviembre"}),
    )

    def clean_archivo(self):
        uploaded = self.cleaned_data["archivo"]

        if uploaded.size > MAX_UPLOAD_BYTES:
            limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            raise forms.ValidationError(
                f"El archivo pesa más de {limit_mb} MB. "
                "Usa el comando de gestión para archivos grandes."
            )

        name = (uploaded.name or "").lower()
        if name and not name.endswith(ALLOWED_EXTENSIONS):
            # No es un rechazo definitivo: sin extensión reconocible el
            # detector mira el contenido. Solo avisamos de formatos claros.
            if "." in name:
                raise forms.ValidationError(
                    "Formato no admitido. Sube un archivo .csv o .json."
                )

        return uploaded

    def clean_nombre(self):
        return (self.cleaned_data.get("nombre") or "").strip()

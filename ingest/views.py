"""Vistas de la app ingest: subir archivos y consultar lo cargado.

Todas exigen sesión iniciada. Es una herramienta interna de carga de archivos:
sin el decorador, cualquiera que descubriera la URL podría listar los datasets,
subir archivos de hasta 50 MB y escribir en la base de datos.

Se usa el mismo `@login_required` que `operacion/views.py`, así que ambos
módulos comparten el login configurado en `settings.LOGIN_URL`.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .forms import UploadForm
from .models import Dataset
from .parsers import ParseError
from .services import PREVIEW_LIMIT, load_file, preview_rows


@login_required
def dataset_list(request):
    """Listado de datasets cargados."""
    return render(
        request,
        "ingest/dataset_list.html",
        {"datasets": Dataset.objects.all()},
    )


@login_required
@require_http_methods(["GET", "POST"])
def upload(request):
    """Formulario de subida. En POST valida, parsea y guarda el archivo."""
    form = UploadForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        uploaded = form.cleaned_data["archivo"]
        try:
            result = load_file(uploaded, name=form.cleaned_data.get("nombre"))
        except ParseError as exc:
            form.add_error("archivo", str(exc))
        else:
            for warning in result.warnings[:5]:
                messages.warning(request, warning)
            if len(result.warnings) > 5:
                messages.warning(
                    request,
                    f"…y {len(result.warnings) - 5} aviso(s) más.",
                )
            messages.success(
                request,
                f"'{result.dataset.name}' cargado: "
                f"{result.dataset.row_count:,} filas, "
                f"{len(result.dataset.columns)} columnas.",
            )
            return redirect("ingest:dataset_detail", pk=result.dataset.pk)

    return render(request, "ingest/upload.html", {"form": form})


@login_required
def dataset_detail(request, pk: int):
    """Ficha de un dataset con una vista previa de sus filas."""
    dataset = get_object_or_404(Dataset, pk=pk)
    rows = preview_rows(dataset, limit=PREVIEW_LIMIT)

    return render(
        request,
        "ingest/dataset_detail.html",
        {
            "dataset": dataset,
            "rows": rows,
            "columns": dataset.columns,
            "preview_limit": PREVIEW_LIMIT,
        },
    )

"""
Generación de informes: PDF, DOCX y gráficos.

Todas las dependencias son **opcionales y perezosas**. Si falta `reportlab`,
`python-docx`, `pandas` o `matplotlib`, el método correspondiente devuelve un
mensaje diciendo qué instalar, en vez de reventar el import del paquete
entero. Es la diferencia entre "no puedo hacer PDF" y "Flux no arranca".

Con matplotlib hay una trampa concreta: su backend por defecto intenta abrir
una ventana. Dentro de Flux eso significa competir con el hilo de Qt de la
UI y, en macOS, un crash duro. Por eso se fuerza el backend "Agg" (solo
archivo) ANTES de importar pyplot.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("app")


class ReportBuilder:
    """Informes en PDF/DOCX y gráficos, guardados en el workspace."""

    def __init__(self):
        from nova.settings import get_settings
        self._settings = get_settings()

    # ── Rutas ─────────────────────────────────────────────────────────

    def _target(self, name: str, extension: str) -> Path:
        """Resuelve el destino validándolo contra el sandbox."""
        from nova.security import check_path, resolve_path

        if not name:
            name = f"nova_informe_{int(time.time())}"
        path = Path(name)
        if path.suffix.lower() != extension:
            path = path.with_suffix(extension)
        if not path.is_absolute():
            path = self._settings.base_dir / "workspace" / "reports" / path

        verdict = check_path(path, write=True)
        if not verdict.allowed:
            raise PermissionError(verdict.reason)

        resolved = resolve_path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    # ── PDF ───────────────────────────────────────────────────────────

    def pdf(self, title: str, sections: list[dict] | str,
            output: str = "", *, images: list[str] | None = None) -> str:
        """Genera un PDF.

        `sections` admite texto suelto o una lista de bloques:
            [{"heading": "...", "text": "...", "table": [[...], ...]}, ...]
        """
        try:
            from reportlab.lib.pagesizes import LETTER
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
            from reportlab.lib.units import cm
            from reportlab.lib import colors
            from reportlab.platypus import (
                SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image,
            )
        except ImportError:
            return ("Para generar PDF hace falta reportlab: "
                    "pip install reportlab")

        try:
            target = self._target(output or title, ".pdf")
        except PermissionError as exc:
            return f"Ruta no permitida: {exc}"

        try:
            styles = getSampleStyleSheet()
            styles.add(ParagraphStyle(
                name="NovaTitle", parent=styles["Title"], fontSize=20,
                spaceAfter=14, textColor=colors.HexColor("#1a1a2e")))

            story = [
                Paragraph(_escape(title), styles["NovaTitle"]),
                Paragraph(
                    f"Generado por Flux · {datetime.now():%d/%m/%Y %H:%M}",
                    styles["Italic"]),
                Spacer(1, 0.6 * cm),
            ]

            blocks = ([{"text": sections}] if isinstance(sections, str)
                      else list(sections or []))

            for block in blocks:
                heading = block.get("heading", "")
                if heading:
                    story.append(Paragraph(_escape(heading), styles["Heading2"]))
                text = block.get("text", "")
                if text:
                    for paragraph in str(text).split("\n\n"):
                        if paragraph.strip():
                            story.append(Paragraph(
                                _escape(paragraph).replace("\n", "<br/>"),
                                styles["BodyText"]))
                    story.append(Spacer(1, 0.3 * cm))

                rows = block.get("table")
                if rows:
                    table = Table([[str(c) for c in row] for row in rows],
                                  hAlign="LEFT")
                    table.setStyle(TableStyle([
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#16213e")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 9),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
                         [colors.white, colors.HexColor("#f2f2f2")]),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]))
                    story.append(table)
                    story.append(Spacer(1, 0.4 * cm))

                image = block.get("image")
                if image and Path(image).exists():
                    story.append(_fit_image(Image, image, cm))
                    story.append(Spacer(1, 0.4 * cm))

            for image in (images or []):
                if Path(image).exists():
                    story.append(_fit_image(Image, image, cm))
                    story.append(Spacer(1, 0.4 * cm))

            SimpleDocTemplate(
                str(target), pagesize=LETTER,
                leftMargin=2 * cm, rightMargin=2 * cm,
                topMargin=2 * cm, bottomMargin=2 * cm,
                title=title, author="Flux",
            ).build(story)

            _log.info("PDF generado: %s", target)
            return str(target)
        except Exception as exc:
            _log.error("PDF falló: %r", exc)
            return f"No pude generar el PDF: {exc}"

    # ── DOCX ──────────────────────────────────────────────────────────

    def docx(self, title: str, sections: list[dict] | str,
             output: str = "") -> str:
        """Genera un Word con la misma estructura de `sections` que el PDF."""
        try:
            from docx import Document
            from docx.shared import Pt, Inches
            from docx.enum.text import WD_ALIGN_PARAGRAPH
        except ImportError:
            return ("Para generar DOCX hace falta python-docx: "
                    "pip install python-docx")

        try:
            target = self._target(output or title, ".docx")
        except PermissionError as exc:
            return f"Ruta no permitida: {exc}"

        try:
            document = Document()
            document.add_heading(title, level=0)
            stamp = document.add_paragraph(
                f"Generado por Flux · {datetime.now():%d/%m/%Y %H:%M}")
            stamp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            stamp.runs[0].italic = True

            blocks = ([{"text": sections}] if isinstance(sections, str)
                      else list(sections or []))

            for block in blocks:
                heading = block.get("heading", "")
                if heading:
                    document.add_heading(str(heading), level=1)
                text = block.get("text", "")
                if text:
                    for paragraph in str(text).split("\n\n"):
                        if paragraph.strip():
                            document.add_paragraph(paragraph.strip())

                rows = block.get("table")
                if rows:
                    table = document.add_table(rows=0, cols=len(rows[0]))
                    table.style = "Light Grid Accent 1"
                    for index, row in enumerate(rows):
                        cells = table.add_row().cells
                        for column, value in enumerate(row):
                            cells[column].text = str(value)
                            if index == 0:
                                for run in cells[column].paragraphs[0].runs:
                                    run.bold = True

                image = block.get("image")
                if image and Path(image).exists():
                    document.add_picture(str(image), width=Inches(6))

            document.save(str(target))
            _log.info("DOCX generado: %s", target)
            return str(target)
        except Exception as exc:
            _log.error("DOCX falló: %r", exc)
            return f"No pude generar el DOCX: {exc}"

    # ── Gráficos ──────────────────────────────────────────────────────

    def chart(self, data, *, kind: str = "bar", title: str = "",
              x: str = "", y: str = "", output: str = "") -> str:
        """Gráfico desde un DataFrame, un dict o una lista de dicts.

        Devuelve la ruta del PNG, lista para incrustar en un PDF/DOCX.
        """
        try:
            import matplotlib
            matplotlib.use("Agg")      # ANTES de pyplot: si no, abre ventana
            import matplotlib.pyplot as plt
        except ImportError:
            return ("Para gráficos hace falta matplotlib: pip install matplotlib")

        try:
            frame = self._as_frame(data)
        except Exception as exc:
            return f"No pude interpretar los datos: {exc}"

        try:
            target = self._target(output or f"grafico_{int(time.time())}", ".png")
        except PermissionError as exc:
            return f"Ruta no permitida: {exc}"

        figure = None
        try:
            figure, axes = plt.subplots(figsize=(9, 5), dpi=130)

            if frame is not None and hasattr(frame, "plot"):
                plot_kwargs = {"ax": axes, "kind": kind}
                if x and x in frame.columns:
                    plot_kwargs["x"] = x
                if y and y in frame.columns:
                    plot_kwargs["y"] = y
                frame.plot(**plot_kwargs)
            else:
                # Sin pandas: dict simple {etiqueta: valor}
                labels = list(data.keys())
                values = list(data.values())
                if kind == "line":
                    axes.plot(labels, values, marker="o")
                elif kind == "pie":
                    axes.pie(values, labels=labels, autopct="%1.1f%%")
                else:
                    axes.bar(labels, values, color="#4a6fa5")

            if title:
                axes.set_title(title, fontsize=13, weight="bold")
            if kind != "pie":
                axes.grid(True, alpha=0.25, linestyle="--")
                axes.spines["top"].set_visible(False)
                axes.spines["right"].set_visible(False)
            figure.tight_layout()
            figure.savefig(str(target), bbox_inches="tight")
            _log.info("Gráfico generado: %s", target)
            return str(target)
        except Exception as exc:
            _log.error("gráfico falló: %r", exc)
            return f"No pude generar el gráfico: {exc}"
        finally:
            # Cerrar la figura SIEMPRE: matplotlib acumula figuras abiertas y
            # eso es una fuga de memoria silenciosa en un proceso largo.
            if figure is not None:
                try:
                    import matplotlib.pyplot as plt
                    plt.close(figure)
                except Exception:
                    pass

    def _as_frame(self, data):
        """Normaliza la entrada a DataFrame si pandas está disponible."""
        try:
            import pandas as pd
        except ImportError:
            return None
        if isinstance(data, pd.DataFrame):
            return data
        if isinstance(data, dict):
            if data and all(not isinstance(v, (list, tuple, dict))
                            for v in data.values()):
                return pd.DataFrame({"etiqueta": list(data.keys()),
                                     "valor": list(data.values())}).set_index("etiqueta")
            return pd.DataFrame(data)
        if isinstance(data, (list, tuple)):
            return pd.DataFrame(list(data))
        return None

    # ── Informe completo asistido por el modelo ───────────────────────

    def from_data(self, data, question: str, *, title: str = "",
                  formats: tuple = ("pdf",), chart_kind: str = "bar") -> dict:
        """Analiza unos datos con el modelo local y arma el informe entero.

        Devuelve {"pdf": ruta, "docx": ruta, "chart": ruta, "analysis": texto}.
        """
        from nova.brain.router import get_router

        try:
            frame = self._as_frame(data)
            preview = (frame.head(25).to_string() if frame is not None
                       else str(data)[:2500])
            shape = f"{len(frame)} filas × {len(frame.columns)} columnas" if frame is not None else ""
        except Exception:
            preview, shape = str(data)[:2500], ""

        try:
            analysis = get_router().think(
                f"Analiza estos datos y responde: {question}\n\n"
                f"{shape}\n\nDATOS:\n{preview}\n\n"
                f"Escribe en español, claro y directo: hallazgos principales, "
                f"cifras que importan y una conclusión. Sin relleno.",
                temperature=0.3,
            )
        except Exception as exc:
            analysis = f"(No pude analizar con el modelo: {exc})"

        report_title = title or question[:80]
        result = {"analysis": analysis}

        chart_path = self.chart(data, kind=chart_kind, title=report_title)
        if Path(str(chart_path)).exists():
            result["chart"] = chart_path

        sections = [{"heading": "Análisis", "text": analysis}]
        if "chart" in result:
            sections.append({"heading": "Gráfico", "image": result["chart"]})
        if frame is not None:
            try:
                rows = [list(frame.reset_index().columns)]
                rows += frame.reset_index().head(20).values.tolist()
                sections.append({"heading": "Datos", "table": rows})
            except Exception:
                pass

        if "pdf" in formats:
            result["pdf"] = self.pdf(report_title, sections)
        if "docx" in formats:
            result["docx"] = self.docx(report_title, sections)
        return result


def _escape(text: str) -> str:
    """Escapa lo que reportlab interpretaría como marcado."""
    return (str(text).replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _fit_image(image_class, path: str, cm):
    """Escala una imagen para que quepa en la página sin deformarse."""
    try:
        from PIL import Image as PILImage
        with PILImage.open(path) as img:
            width, height = img.size
        max_width = 16 * cm
        ratio = min(1.0, max_width / width)
        return image_class(str(path), width=width * ratio, height=height * ratio)
    except Exception:
        return image_class(str(path), width=16 * cm, height=9 * cm)


_reports: ReportBuilder | None = None


def get_reports() -> ReportBuilder:
    global _reports
    if _reports is None:
        _reports = ReportBuilder()
    return _reports

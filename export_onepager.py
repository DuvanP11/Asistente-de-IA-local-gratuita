"""
Exporta el one-pager de Servicios de ByteNova a PDF y PNG.

Uso:  python export_onepager.py
Salida:  C:\\Users\\Picap\\Desktop\\ByteNova\\ByteNova-Servicios.pdf  (y .png)

Re-ejecútalo cada vez que edites web/servicios_onepager.html.
"""

import pathlib

from playwright.sync_api import sync_playwright

_BASE   = pathlib.Path(__file__).resolve().parent
_SOURCE = _BASE / "web" / "servicios_onepager.html"
_OUTDIR = pathlib.Path(r"C:\Users\Picap\Desktop\ByteNova")


def main() -> None:
    if not _SOURCE.exists():
        raise SystemExit(f"No existe {_SOURCE}")
    _OUTDIR.mkdir(parents=True, exist_ok=True)
    pdf_path = _OUTDIR / "ByteNova-Servicios.pdf"
    png_path = _OUTDIR / "ByteNova-Servicios.png"

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 820, "height": 1200})
        page.goto(_SOURCE.resolve().as_uri())
        page.wait_for_timeout(600)  # let fonts/gradients settle

        # PDF — A4, conserva los fondos oscuros.
        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            margin={"top": "0", "bottom": "0", "left": "0", "right": "0"},
        )
        # PNG — captura toda la página de una sola imagen alta.
        page.screenshot(path=str(png_path), full_page=True)
        browser.close()

    print(f"PDF -> {pdf_path}  ({pdf_path.stat().st_size // 1024} KB)")
    print(f"PNG -> {png_path}  ({png_path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()

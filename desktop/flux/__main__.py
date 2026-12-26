"""Arranque. `python -m flux` abre la ventana; `--navegador` usa el navegador (desarrollo)."""
import argparse
import threading

from .datos import Datos
from .servidor import Flux, Llaves


def main():
    a = argparse.ArgumentParser(prog="flux")
    a.add_argument("--navegador", action="store_true", help="muestra la dirección en vez de abrir la ventana")
    a.add_argument("--puerto", type=int, default=0)
    a.add_argument("--autoprueba", metavar="ARCHIVO", help="comprueba el empaquetado y escribe el resultado")
    op = a.parse_args()
    if op.autoprueba:
        from .claude import cliente
        from .servidor import WEB
        api = cliente("prueba")
        ok = hasattr(api.beta.messages, "stream") and (WEB / "app.js").is_file() and Llaves().leer("prueba") is None
        with open(op.autoprueba, "w", encoding="utf-8") as f:
            f.write("ok" if ok else "falla")
        return
    flux = Flux(Datos(), Llaves())
    url = flux.servir(op.puerto)
    if op.navegador:
        print(url, flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            flux.cerrar()
        return
    import webview
    ventana = webview.create_window("Flux", url, width=1180, height=780, min_size=(420, 520),
                                    background_color="#101218", text_select=True)

    def elegir():
        r = ventana.create_file_dialog(webview.FileDialog.FOLDER)
        return r[0] if r else None
    flux.elegir_carpeta = elegir
    webview.start()
    flux.cerrar()


if __name__ == "__main__":
    main()

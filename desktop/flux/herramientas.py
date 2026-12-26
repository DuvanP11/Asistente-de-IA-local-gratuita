"""Lo que Flux puede hacer. Leer es libre dentro del proyecto; cambiar o ejecutar pide permiso."""
import difflib
import fnmatch
import os
import subprocess
from pathlib import Path

SENSIBLES = (".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*", "id_ed25519*", "*.kdbx",
             "credentials*", "secrets*", ".npmrc", ".pypirc", ".netrc", ".git-credentials")
IGNORAR = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".idea"}
MAX_LECTURA, MAX_SALIDA, MAX_ARCHIVO = 60_000, 12_000, 2_000_000


class Error(Exception):
    """Problema que el modelo puede leer y corregir."""


def _def(nombre, descripcion, **campos):
    obligatorios = [k for k, v in campos.items() if not v.startswith("(opcional)")]
    return {"type": "function", "function": {"name": nombre, "description": descripcion, "parameters": {
        "type": "object", "required": obligatorios,
        "properties": {k: {"type": "string", "description": v} for k, v in campos.items()}}}}


MEMORIA = [_def("recordar", "Guarda un dato duradero sobre la persona cuando pida recordarlo.",
                texto="El dato, en una frase corta"),
           _def("buscar_notas", "Busca en las notas de Obsidian de la persona. Úsala solo si pregunta por sus notas.",
                texto="Una a tres palabras clave")]
CODIGO = [
    _def("listar", "Lista los archivos de una carpeta del proyecto.", ruta="Carpeta relativa; . es la raíz"),
    _def("leer", "Lee un archivo de texto del proyecto.", ruta="Ruta relativa",
         desde="(opcional) línea inicial, si el archivo es largo"),
    _def("buscar", "Busca un texto literal en los archivos del proyecto.", texto="Texto a buscar",
         patron="(opcional) filtro de nombre, por ejemplo *.py"),
    _def("editar", "Reemplaza un fragmento que aparece una sola vez en un archivo.", ruta="Ruta relativa",
         antes="Fragmento exacto actual", despues="Fragmento nuevo"),
    _def("escribir", "Crea un archivo o reemplaza todo su contenido.", ruta="Ruta relativa",
         contenido="Contenido completo"),
    _def("ejecutar", "Ejecuta un comando en la carpeta del proyecto (PowerShell en Windows).",
         comando="Comando que termina solo; no uses programas interactivos"),
]
ESQUEMAS = {d["function"]["name"]: d["function"]["parameters"] for d in MEMORIA + CODIGO}


def validar_proyecto(texto):
    ruta = Path(texto).expanduser().resolve()
    if not ruta.is_dir():
        raise Error("Esa carpeta no existe.")
    if ruta == Path(ruta.anchor) or ruta == Path.home().resolve() or ruta in Path.home().resolve().parents:
        raise Error("Elige la carpeta de un proyecto, no todo el disco ni tu carpeta personal.")
    return ruta


def validar(nombre, args):
    esquema = ESQUEMAS.get(nombre)
    if not esquema:
        raise Error(f"No existe la herramienta {nombre}.")
    if not isinstance(args, dict):
        raise Error("Los argumentos deben ser un objeto JSON.")
    for k in esquema["required"]:
        if not isinstance(args.get(k), str):
            raise Error(f"Falta el argumento de texto «{k}».")


class Herramientas:
    def __init__(self, memoria, proyecto=None):
        self.memoria = memoria
        self.raiz = Path(proyecto).resolve() if proyecto else None

    def definiciones(self):
        return MEMORIA + (CODIGO if self.raiz else [])

    def _ruta(self, texto):
        if not self.raiz:
            raise Error("No hay un proyecto abierto.")
        ruta = (self.raiz / texto).resolve()
        if not ruta.is_relative_to(self.raiz):
            raise Error("Esa ruta está fuera del proyecto.")
        if self._sensible(ruta):
            raise Error("Ese archivo puede tener claves; Flux no lo abre ni lo cambia.")
        if ".git" in ruta.relative_to(self.raiz).parts:
            raise Error("La carpeta .git no se toca.")
        return ruta

    def _sensible(self, ruta):
        return any(fnmatch.fnmatch(parte.lower(), s) for parte in ruta.relative_to(self.raiz).parts
                   for s in SENSIBLES)

    def _leer(self, ruta):
        if not ruta.is_file():
            raise Error("Ese archivo no existe.")
        if ruta.stat().st_size > MAX_ARCHIVO:
            raise Error("El archivo es demasiado grande.")
        try:
            with open(ruta, encoding="utf-8", newline="") as f:
                return f.read()
        except UnicodeDecodeError:
            raise Error("No es un archivo de texto UTF-8.") from None

    def preparar(self, nombre, args):
        """Valida y devuelve (permiso, hacer). permiso es None si no hace falta preguntar."""
        validar(nombre, args)
        if nombre not in ("recordar", "buscar_notas") and not self.raiz:
            raise Error("No hay un proyecto abierto.")
        return getattr(self, "h_" + nombre)(args)

    def h_buscar_notas(self, a):
        notas = self.memoria.buscar(a["texto"])
        if not notas:
            return None, lambda _: "No hay notas con esas palabras, o Obsidian no está conectado."
        return {"tipo": "notas", "titulo": "Enviar estas notas al modelo", "detalle": "\n\n".join(
            f"{r}\n{t}" for r, t in notas)}, lambda _: "\n\n".join(f"## {r}\n{t}" for r, t in notas)

    def h_recordar(self, a):
        texto = a["texto"].strip()[:300]
        if not texto:
            raise Error("No hay nada que recordar.")
        if not self.memoria.boveda():
            self.memoria.recordar(texto)  # explica que falta Obsidian

        def hacer(_):
            self.memoria.recordar(texto)
            return "Guardado en la memoria, en Obsidian."
        return {"tipo": "memoria", "titulo": "Guardar en la memoria", "detalle": texto}, hacer

    def h_listar(self, a):
        ruta = self._ruta(a["ruta"] or ".")
        if not ruta.is_dir():
            raise Error("Esa carpeta no existe.")
        filas = [(e.name + "/") if e.is_dir() else e.name for e in
                 sorted(ruta.iterdir(), key=lambda e: (e.is_file(), e.name.lower())) if e.name not in IGNORAR]
        extra = f"\n… y {len(filas) - 300} más" if len(filas) > 300 else ""
        return None, lambda _: ("\n".join(filas[:300]) + extra) or "(vacía)"

    def _desde(self, a):
        try:
            return max(1, int(a.get("desde") or 1))
        except (TypeError, ValueError):
            raise Error("«desde» debe ser un número de línea.") from None

    def h_leer(self, a):
        lineas, desde = self._leer(self._ruta(a["ruta"])).splitlines(), self._desde(a)
        salida, total = [], 0
        for n, linea in enumerate(lineas[desde - 1:], desde):
            fila = f"{n}\t{linea}"
            total += len(fila) + 1
            if total > MAX_LECTURA:
                salida.append(f"[sigue: pide desde={n}]")
                break
            salida.append(fila)
        texto = "\n".join(salida) or "(vacío)"
        return None, lambda _: texto

    def h_buscar(self, a):
        texto, patron = a["texto"], a.get("patron") or "*"
        if not texto:
            raise Error("Escribe qué buscar.")

        def hacer(cancelado):
            salida = []
            for carpeta, subs, archivos in os.walk(self.raiz):
                subs[:] = [s for s in subs if s not in IGNORAR]
                for nombre in fnmatch.filter(archivos, patron):
                    if cancelado():
                        return "Cancelado."
                    ruta = Path(carpeta, nombre)
                    try:
                        self._ruta(str(ruta))
                        contenido = self._leer(ruta)
                    except (Error, OSError):
                        continue
                    for n, linea in enumerate(contenido.splitlines(), 1):
                        if texto.lower() in linea.lower():
                            salida.append(f"{ruta.relative_to(self.raiz).as_posix()}:{n}: {linea.strip()[:200]}")
                            if len(salida) >= 100:
                                return "\n".join(salida) + "\n[hay más resultados]"
            return "\n".join(salida) or "Sin resultados."
        return None, hacer

    def _cambio(self, ruta, antes, nuevo, existia):
        rel = ruta.relative_to(self.raiz).as_posix()
        diff = "\n".join(difflib.unified_diff(antes.splitlines(), nuevo.splitlines(), rel, rel, lineterm=""))

        def hacer(_):
            self._ruta(rel)
            if ruta.is_file() != existia or (existia and self._leer(ruta) != antes):
                raise Error("El archivo cambió mientras esperaba el permiso. Vuelve a leerlo.")
            ruta.parent.mkdir(parents=True, exist_ok=True)
            with open(ruta, "w", encoding="utf-8", newline="") as f:
                f.write(nuevo)
            return f"Listo: {rel}"
        return {"tipo": "cambio", "titulo": ("Cambiar " if existia else "Crear ") + rel,
                "detalle": diff or "(sin diferencias)"}, hacer

    def h_editar(self, a):
        ruta = self._ruta(a["ruta"])
        actual, viejo, nuevo = self._leer(ruta), a["antes"], a["despues"]
        if "\r\n" in actual:
            viejo, nuevo = (s.replace("\r\n", "\n").replace("\n", "\r\n") for s in (viejo, nuevo))
        veces = actual.count(viejo) if viejo else 0
        if veces != 1:
            raise Error(f"El fragmento aparece {veces} veces; debe aparecer exactamente una.")
        return self._cambio(ruta, actual, actual.replace(viejo, nuevo), True)

    def h_escribir(self, a):
        ruta = self._ruta(a["ruta"])
        if ruta.is_dir():
            raise Error("Esa ruta es una carpeta.")
        existe = ruta.is_file()
        return self._cambio(ruta, self._leer(ruta) if existe else "", a["contenido"], existe)

    def h_ejecutar(self, a):
        comando = a["comando"].strip()
        if not comando:
            raise Error("El comando está vacío.")
        return {"tipo": "comando", "titulo": f"Ejecutar en {self.raiz.name}", "detalle": comando}, \
            lambda cancelado: self._correr(comando, cancelado)

    def _correr(self, comando, cancelado, limite=120):
        if os.name == "nt":
            orden = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + comando]
            extra = {"creationflags": subprocess.CREATE_NO_WINDOW}
        else:
            orden, extra = ["/bin/sh", "-c", comando], {"start_new_session": True}
        p = subprocess.Popen(orden, cwd=self.raiz, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, **extra)
        aviso, pasos = "", 0
        while True:
            try:
                salida, _ = p.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                pasos += 1
                if cancelado() or pasos > limite * 2:
                    aviso = "\n[detenido]" if cancelado() else f"\n[detenido: pasó de {limite} s]"
                    self._matar(p)
                    try:
                        salida, _ = p.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        salida = b""
                    break
        texto = salida.decode("utf-8", "replace").strip()
        if len(texto) > MAX_SALIDA:
            texto = texto[:4000] + "\n[…recortado…]\n" + texto[-8000:]
        return f"Código de salida: {p.returncode}\n{texto}{aviso}"

    @staticmethod
    def _matar(p):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            import signal
            os.killpg(p.pid, signal.SIGKILL)


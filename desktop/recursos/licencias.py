"""Reúne las licencias de los componentes instalados en build/LICENCIAS.txt."""
from importlib import metadata
from pathlib import Path

FUERA = {"pip", "pytest", "pyinstaller", "pyinstaller-hooks-contrib", "iniconfig", "pluggy", "altgraph", "pefile"}
salida = ["Flux Desktop incluye estos componentes de terceros, con sus licencias.\n"]
for d in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
    if d.metadata["Name"].lower() in FUERA:
        continue
    salida.append(f"\n{'=' * 70}\n{d.metadata['Name']} {d.version}: "
                  f"{d.metadata.get('License-Expression') or (d.metadata.get('License') or 'ver texto').splitlines()[0]}\n")
    for f in d.files or []:
        if any(p in f.name.upper() for p in ("LICENSE", "LICENCE", "COPYING", "NOTICE")) and f.suffix != ".py":
            salida.append(f.locate().read_text(encoding="utf-8", errors="replace"))
Path("build").mkdir(exist_ok=True)
Path("build/LICENCIAS.txt").write_text("\n".join(salida), encoding="utf-8")

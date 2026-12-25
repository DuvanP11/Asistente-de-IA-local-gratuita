#!/usr/bin/env bash
#
# Arranca —o diagnostica— los servicios del Designer sin arrancar Flux entera.
#
# Para qué sirve: probar el diseño 3D por su cuenta, dejar el generador de
# imágenes precargado antes de una sesión larga, o averiguar por qué «diseña
# una lámpara» no hace nada.
#
#   ./start_designer.sh              # levanta el generador de conceptos
#   ./start_designer.sh --doctor     # solo diagnóstico, no arranca nada
#   ./start_designer.sh --blender    # además abre Blender con el puente
#   ./start_designer.sh --stop       # cierra lo que haya arrancado
#

set -euo pipefail

cd "$(dirname "$0")"

VERDE='\033[0;32m'; AMARILLO='\033[1;33m'; ROJO='\033[0;31m'
AZUL='\033[0;34m'; GRIS='\033[0;90m'; NC='\033[0m'

PYTHON=".venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="python3"

ACCION="arrancar"
CON_BLENDER=0
for arg in "$@"; do
  case "$arg" in
    --doctor|-d)  ACCION="doctor" ;;
    --stop|-s)    ACCION="parar" ;;
    --blender|-b) CON_BLENDER=1 ;;
    -h|--help)    sed -n '2,14p' "$0"; exit 0 ;;
  esac
done

echo -e "${AZUL}══════════════════════════════════════════════════════════${NC}"
echo -e "${AZUL}  FLUX DESIGNER${NC}"
echo -e "${AZUL}══════════════════════════════════════════════════════════${NC}"

if [ "$ACCION" = "doctor" ]; then
  exec "$PYTHON" -c "
from nova.designer import get_designer
print(get_designer().doctor())
"
fi

if [ "$ACCION" = "parar" ]; then
  exec "$PYTHON" -c "
from nova.designer import get_designer
from nova.designer.concept import service

d = get_designer()
print('Servidor de conceptos:', service.stop_server())
print('Blender:', d.bridge.stop(force=True))
"
fi

echo -e "${GRIS}  Arrancando el generador de conceptos…${NC}"
echo -e "${GRIS}  (la primera vez carga 4 GB de pesos: puede tardar un minuto)${NC}"
echo

"$PYTHON" - "$CON_BLENDER" <<'PYEOF'
import sys

from nova.designer import get_designer
from nova.designer.concept import service

designer = get_designer()
designer.start()

try:
    resultado = service.start_server(wait=180)
    print(f"  ✓ conceptos: {resultado.get('url', 'listo')}")
except Exception as exc:
    print(f"  ✗ conceptos: {exc}")

if sys.argv[1] == "1":
    try:
        print("  · abriendo Blender…")
        print(f"  ✓ blender: {designer.bridge.start(wait=120)}")
    except Exception as exc:
        print(f"  ✗ blender: {exc}")

print()
print(designer.doctor())
PYEOF

echo
echo -e "${VERDE}  Servicios en marcha.${NC}"
echo -e "${GRIS}  Siguen vivos aunque cierres esta terminal.${NC}"
echo -e "${GRIS}  Para pararlos: ./start_designer.sh --stop${NC}"
echo

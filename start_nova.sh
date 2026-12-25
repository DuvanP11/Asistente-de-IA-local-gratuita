#!/bin/bash
# Alias de compatibilidad: ahora es start_flux.sh.
exec "$(cd "$(dirname "$0")" && pwd)/start_flux.sh" "$@"

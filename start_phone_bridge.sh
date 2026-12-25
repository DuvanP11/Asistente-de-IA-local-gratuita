#!/bin/zsh
# Arranca el puente entre Flux y el teléfono.
# Muestra la URL y el token que hay que escribir en la app de Android.
cd "$(dirname "$0")" || exit 1

if [[ ! -x ./.venv/bin/python ]]; then
  echo "No encuentro ./.venv/bin/python en $(pwd)"
  exit 1
fi

# Ollama tiene que estar arriba: es quien piensa.
if ! curl -s --max-time 3 http://localhost:11434/api/tags >/dev/null; then
  echo "Ollama no responde en el puerto 11434. Abre Ollama.app y vuelve a intentar."
  exit 1
fi

exec ./.venv/bin/python phone_bridge.py

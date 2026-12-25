#!/usr/bin/env bash
#
# Sincroniza el vault de Obsidian (la memoria de Flux) con su repo privado.
#
#   scripts/sync_vault.sh            sincroniza: baja, fusiona y sube
#   scripts/sync_vault.sh --status   solo informa, no toca nada
#
# Pensado para correr solo (launchd, cron) o a mano. Es idempotente: si no hay
# cambios ni en local ni en remoto, no hace nada y sale con 0.
#
# POR QUÉ UN REPO APARTE Y PRIVADO
# --------------------------------
# El repo del código (Asistente-de-IA-local-gratuita) es PÚBLICO. El vault
# contiene datos de salud, procesos de selección y métricas internas de la
# empresa. No pueden compartir repositorio. Este script se niega a subir a un
# remoto público, y esa comprobación no es opcional: es la que evita publicar
# la vida entera del usuario por un despiste de configuración.

set -uo pipefail

VAULT="${OBSIDIAN_VAULT:-$HOME/Documents/Obsidian Vault}"
VAULT="${VAULT/#\~/$HOME}"

rojo()  { printf '\033[31m%s\033[0m\n' "$*"; }
verde() { printf '\033[32m%s\033[0m\n' "$*"; }
gris()  { printf '\033[90m%s\033[0m\n' "$*"; }

if [ ! -d "$VAULT" ]; then
    rojo "❌ No existe el vault: $VAULT"
    exit 1
fi
cd "$VAULT" || exit 1

if [ ! -d .git ]; then
    rojo "❌ El vault no es un repo git. Inicialízalo con:"
    echo "   cd \"$VAULT\" && git init"
    exit 1
fi

# ── Comprobación de seguridad: el remoto no puede ser público ─────────
remoto="$(git remote get-url origin 2>/dev/null || true)"

if [ -n "$remoto" ]; then
    # `gh` conoce la visibilidad real; si no está o falla, se avisa y se para,
    # que es la opción segura cuando lo que está en juego es publicar esto.
    # git@github.com:User/repo.git  |  https://github.com/User/repo.git → User/repo
    slug="${remoto#git@github.com:}"
    slug="${slug#https://github.com/}"
    slug="${slug%.git}"
    if printf '%s' "$remoto" | grep -q 'github\.com'; then
        visibilidad="$(gh repo view "$slug" --json visibility -q .visibility 2>/dev/null || echo DESCONOCIDA)"
        if [ "$visibilidad" = "PUBLIC" ]; then
            # Llaves obligatorias: macOS trae bash 3.2, que no es consciente de
            # UTF-8 al delimitar nombres de variable y se comería el «»» como
            # parte del identificador («slug»: unbound variable).
            rojo "🛑 ABORTADO: el remoto «${slug}» es PÚBLICO."
            rojo "   El vault lleva datos personales y de empresa. No se sube."
            exit 1
        elif [ "$visibilidad" = "DESCONOCIDA" ]; then
            rojo "⚠️  No pude confirmar que «${slug}» sea privado (¿gh sin sesión?)."
            rojo "   No subo nada hasta poder comprobarlo. Prueba: gh auth login"
            exit 1
        fi
        gris "   remoto: $slug ($visibilidad)"
    fi
fi

# ── Estado ────────────────────────────────────────────────────────────
pendientes="$(git status --porcelain | wc -l | tr -d ' ')"

if [ "${1:-}" = "--status" ]; then
    total="$(find . -name '*.md' -not -path './.obsidian/*' | wc -l | tr -d ' ')"
    sincronizadas="$(git ls-files '*.md' | wc -l | tr -d ' ')"
    excluidas=$((total - sincronizadas))

    echo "Vault:   $VAULT"
    echo "Remoto:  ${remoto:-(ninguno)}"
    echo "Notas:   $total en total"
    echo "         $sincronizadas respaldadas en el remoto"
    echo "Cambios sin guardar: $pendientes"

    # Distinguir «respaldadas» de «existen» no es un adorno: sin esto, un
    # «14 notas, 0 cambios sin guardar» se lee como «las 14 están a salvo»,
    # y las excluidas solo viven en este equipo. Justo al revés de lo que
    # uno asume al ver un estado en verde.
    if [ "$excluidas" -gt 0 ]; then
        echo
        rojo "⚠️  $excluidas nota(s) NO se respaldan (solo en este equipo):"
        find . -name '*.md' -not -path './.obsidian/*' \
            | sed 's#^\./##' \
            | git check-ignore --stdin 2>/dev/null \
            | sed 's/^/     /'
        gris "     Excluidas a propósito en .gitignore del vault."
        gris "     Si pierdes este Mac, se pierden. Cópialas aparte si importan."
    fi

    echo
    git --no-pager log --oneline -5 2>/dev/null || echo "(sin commits todavía)"
    exit 0
fi

# ── Guardar lo local ──────────────────────────────────────────────────
if [ "$pendientes" -gt 0 ]; then
    git add -A
    git commit -q -m "memoria: $(date '+%Y-%m-%d %H:%M') ($pendientes cambio(s))"
    verde "✅ $pendientes cambio(s) guardado(s)"
else
    gris "   sin cambios locales"
fi

[ -z "$remoto" ] && { gris "   sin remoto configurado; solo historial local"; exit 0; }

# ── Bajar lo de otros equipos ─────────────────────────────────────────
# Solo si el remoto ya tiene rama: en un repo recién creado no existe, y
# `pull` fallaría con un error de conflicto que no lo es. Es exactamente el
# caso de la primera sincronización, así que conviene distinguirlo.
if git ls-remote --exit-code --heads origin main >/dev/null 2>&1; then
    # --rebase para que el historial quede lineal en vez de lleno de merges
    # automáticos, que en un vault no aportan nada y estorban al leer el log.
    if ! git pull --rebase --autostash -q origin main 2>/dev/null; then
        rojo "⚠️  Conflicto al fusionar. NO se ha perdido nada:"
        rojo "   tus cambios están en el commit local, el rebase quedó a medias."
        echo "   Resuélvelo con:  cd \"$VAULT\" && git status"
        echo "   O deshaz con:    git rebase --abort"
        exit 1
    fi
else
    gris "   el remoto está vacío; esta es la primera subida"
fi

# ── Subir ─────────────────────────────────────────────────────────────
if git push -q origin main 2>/dev/null; then
    verde "☁️  Sincronizado con $slug"
else
    rojo "⚠️  No pude subir. ¿Sin red, o el remoto no existe todavía?"
    gris "   Los cambios están a salvo en el repo local."
    exit 1
fi

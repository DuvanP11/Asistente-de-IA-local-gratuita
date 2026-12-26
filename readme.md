# Flux

**Asistente personal de IA para el computador: conversa por voz, ve, recuerda, programa y se repara solo.**

Flux funciona en Windows, macOS y Linux. Combina voz en tiempo real, modelos locales con Ollama, memoria a largo plazo
en Obsidian y un agente de programación propio, **FluxCode**. Tiene además una app para Android y una versión ligera para Windows, iPhone, iPad y Android.

## Qué hace

| Módulo | Para qué sirve | Código |
|---|---|---|
| **Flux Desktop** | App ligera para Windows, con chat, FluxCode y memoria en Obsidian, y versión para celular y tablet. Usa modelos gratuitos en la nube; Claude y Ollama son opcionales | [`desktop`](desktop/README.md) |
| **FluxCode** | Agente de programación en la terminal con modelos locales. Lee el proyecto, propone cambios con su diff y pide permiso antes de aplicarlos | [`nova/novacode`](nova/novacode/README.md) |
| **Memoria** | Guarda los recuerdos como notas de Obsidian que puedes editar, buscar o borrar | `nova/memory` |
| **Autorreparación** | 23 sondas vigilan el sistema, diagnostican fallos y aplican reparaciones que se pueden revertir | [`nova/healing`](nova/healing/README.md) |
| **Flux Designer** | Describes un objeto y genera conceptos, la malla 3D en Blender y el archivo STL | [`nova/designer`](nova/designer/README.md) |
| **Visión** | Reconocimiento facial que se procesa en tu equipo | `nova/vision` |
| **Código y Git** | Índice semántico de proyectos y operaciones de Git con protecciones | `nova/code`, `nova/vcs` |
| **Navegador y equipo** | Abre aplicaciones, maneja archivos y automatiza tareas web | `nova/browser`, `nova/computer`, `actions` |
| **Persistencia** | Recupera sesiones y tareas después de un reinicio | `nova/persistence` |
| **API local y teléfono** | Conecta otras herramientas y la app de Android por la red local | `nova/api`, [`nova-phone`](nova-phone/README.md) |

## Cómo está construido

- **Python** para el asistente, con interfaz de escritorio en PyQt6.
- **Ollama** para los modelos locales y **Gemini** para la voz en tiempo real.
- **SQLite, ChromaDB y Obsidian** para el estado y la memoria.
- **Playwright** para el navegador y **Android** para el teléfono.

Cada módulo de `nova/` está aislado: si uno falla, el asistente sigue funcionando sin él.
La arquitectura completa está en [`README_FLUX.md`](README_FLUX.md).

## Descargar Flux

La forma más fácil de usar Flux. No descarga modelos ni necesita conocimientos técnicos.

- **Windows 10 u 11:** [descargar el instalador](https://github.com/DuvanP11/Asistente-de-IA-local-gratuita/releases/latest/download/Flux-Desktop-Setup.exe)
- **iPhone, iPad y Android:** [abrir Flux](https://portafolio-alpha-lyart-26.vercel.app/flux/) y agregarlo a la pantalla de inicio

La [guía paso a paso](desktop/GUIA.md) explica cómo conectar las IA gratuitas, Claude, Ollama y la memoria.

## Instalación del asistente completo

Necesitas Python 3.11 o 3.12, un micrófono y una clave gratuita de Gemini para la voz. Ollama es opcional.

```bash
git clone https://github.com/DuvanP11/Asistente-de-IA-local-gratuita.git
cd Asistente-de-IA-local-gratuita
./start_flux.sh --setup     # Windows: start_flux.bat --setup
./start_flux.sh             # Windows: start_flux.bat
```

La guía paso a paso está en [`INSTALAR.md`](INSTALAR.md). Para usar solo el agente de programación en macOS o Linux:

```bash
ln -sf "$PWD/fluxcode" ~/.local/bin/fluxcode
fluxcode
```

## Hecho por

Hecho por **Fluxa** · [fluxa-ia.com](https://fluxa-ia.com)  
Desarrollo: Duvan Perilla · [github.com/DuvanP11](https://github.com/DuvanP11)

## Licencia y créditos

Uso personal y no comercial. Los créditos y licencias de terceros están en [`CREDITOS.md`](CREDITOS.md).

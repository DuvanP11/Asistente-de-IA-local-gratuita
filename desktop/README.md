# Flux Desktop

Asistente personal de escritorio para Windows, hecho por **Fluxa**. Los modelos corren en la nube, así que el equipo
no descarga ni carga modelos.

- **Chat** con historial, búsqueda y memoria editable.
- **FluxCode**: abre la carpeta de un proyecto; lee, busca, edita y ejecuta comandos. Cada cambio y cada comando pide permiso.
- **Memoria en Obsidian**: Flux detecta Obsidian y guarda los recuerdos en `Flux/Memoria.md` de tu bóveda; si no está
  instalado, muestra el enlace de descarga y se conecta solo después.
- **Tú eliges el modelo**: el selector junto al mensaje. Claude es opcional y de pago; Ollama es opcional y corre en tu
  equipo. Si eliges uno de ellos, Flux no cambia a otro por su cuenta.
- **Automático, solo con modelos gratuitos**: empieza por Gemini y, si se agota la cuota, sigue con Mistral, Groq y OpenRouter (los que tengan clave).

## Usar

- **Windows:** [descarga el instalador](https://github.com/DuvanP11/Asistente-de-IA-local-gratuita/releases/latest/download/Flux-Desktop-Setup.exe).
- **iPhone, iPad y Android:** abre [Flux en el navegador](https://portafolio-alpha-lyart-26.vercel.app/flux/) y agrégalo a la pantalla de inicio.

La [guía paso a paso](GUIA.md) explica cómo conectar las IA gratuitas, Claude, Ollama y la memoria. Desde el código fuente,
en Windows, usa `iniciar.bat` (necesita Python 3.11 o posterior).

En automático, para no pagar nunca, crea las claves en cuentas o proyectos **sin facturación activada**: Flux elige modelos con plan
gratuito, pero quien cobra o no es la cuenta de la clave.

## Privacidad

- Las conversaciones se guardan en `%LOCALAPPDATA%\Flux\flux.db`, sin cifrar.
- Las claves se guardan en el Administrador de credenciales de Windows.
- Los recuerdos son texto sin cifrar en tu bóveda. El resto de tus notas solo se envía al modelo si autorizas la búsqueda.
- Lo que escribes, tu memoria y lo que FluxCode lee se envían al proveedor que responde. En el plan gratuito, Google
  usa ese contenido para mejorar sus productos, y Mistral puede entrenar con él: no compartas datos confidenciales.
- FluxCode no abre archivos fuera del proyecto ni los que suelen tener claves (`.env`, `*.pem`…). Los **comandos** que
  autorices no tienen ese límite: corren con tus permisos de Windows.

## Desarrollo

```
.venv\Scripts\python -m pip install pytest
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m flux --navegador
```

Las pruebas usan proveedores simulados: no gastan cuota ni salen a internet.

Para crear el instalador: `construir.bat` y después `recursos\instalador.iss` con Inno Setup 6. La versión móvil está en
`movil/` y reutiliza la interfaz de `flux/web`: `npm install` dentro de `movil/` y luego `python movil/construir.py`.

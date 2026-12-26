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

Doble clic en `iniciar.bat` (necesita Python 3.11 o posterior), o crea el ejecutable con `construir.bat` después de
haber usado `iniciar.bat` una vez. En **Ajustes** agrega al menos una clave gratuita:
[Gemini](https://aistudio.google.com/apikey), [Mistral](https://console.mistral.ai/api-keys), [Groq](https://console.groq.com/keys),
[OpenRouter](https://openrouter.ai/settings/keys).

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

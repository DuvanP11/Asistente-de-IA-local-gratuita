# Preview web local de FluxCode

FluxCode puede servir temporalmente un archivo o una carpeta del proyecto con
la herramienta `preview` o el comando `/preview`.

- Solo escucha en la interfaz loopback (`127.0.0.1`), con URL `localhost`.
- Usa un puerto efímero por defecto (`puerto=0`) y un único servidor activo.
- La ruta se resuelve dentro del proyecto; traversal, enlaces simbólicos que
  escapen y archivos de más de 10 MiB se rechazan.
- `/preview off` detiene el servidor. También se limpia al salir del REPL.
- La herramienta es mutante y pasa por los permisos del agente cuando la usa
  el modelo. No crea procesos externos ni hace llamadas de red.

Esto **no** publica el proyecto. Los túneles públicos (por ejemplo,
ngrok/cloudflared) están fuera de alcance y requieren autorización explícita
del usuario y un proveedor instalado; FluxCode no los ejecuta automáticamente.

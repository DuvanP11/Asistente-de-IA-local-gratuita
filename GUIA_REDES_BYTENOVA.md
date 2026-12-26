# Guía — Publicar tarjetas ByteNova automáticamente

Objetivo: que JARVIS publique solo las tarjetas en LinkedIn e Instagram/Facebook,
gratis (sin pagar publicidad), en el horario del plan (martes y jueves 7–9am).

Esta guía tiene 3 partes. **Esta primera entrega cubre la Parte 1 y 2** (crear las
cuentas). Las apps de desarrollador y el código vienen después.

> Nota: Facebook e Instagram cambian sus menús cada cierto tiempo. Si un botón no
> se llama exactamente igual, busca el que cumpla la misma función — el objetivo
> de cada paso está descrito.

---

## PARTE 1 — Crear la Página de Facebook de ByteNova

**Por qué:** la API de Meta NO puede publicar en un perfil personal de Facebook.
Necesita una *Página*. Además, el Instagram de empresa tiene que estar vinculado
a una Página para poder publicar por API.

Una Página NO es una cuenta nueva: "cuelga" de tu cuenta personal de Facebook,
pero es pública e independiente. Tu perfil personal no aparece.

1. Entra a **facebook.com** desde el computador con tu cuenta personal.
2. Ve directo a **facebook.com/pages/create** (o: menú ▾ arriba a la derecha →
   "Páginas" → "Crear nueva página").
3. **Nombre de la página:** `ByteNova`
4. **Categoría:** escribe y elige una de estas — `Servicio de software`,
   `Consultor` o `Tecnología de la información`.
5. **Biografía:** algo corto, por ejemplo:
   `Automatizo procesos manuales y detección de fraude. Tu equipo recupera su tiempo.`
6. Pulsa **Crear página**.
7. Sube **foto de perfil** (el logo de ByteNova) y una **foto de portada**.
8. En la sección de información de la página, agrega el **sitio web:**
   `https://duvanp11.github.io/bytenova`
9. Guarda los cambios.

✅ Al terminar tienes una Página pública llamada **ByteNova**.

---

## PARTE 2 — Cuenta de Instagram Business y vincularla a la Página

**Por qué:** la API de publicación de Instagram solo funciona con cuentas
**Business** (de empresa), y deben estar vinculadas a la Página de Facebook.

### 2.1 — Tener una cuenta de Instagram para ByteNova
- Si ya tienes una cuenta de Instagram dedicada a ByteNova, úsala.
- Si no, crea una nueva en la app de Instagram. Usuario sugerido: `bytenova`,
  `bytenova.co` o similar (el que esté libre).

### 2.2 — Convertirla en cuenta de empresa (Business)
1. Abre Instagram → tu **Perfil** → menú **☰** (arriba a la derecha).
2. **Configuración y privacidad** → busca **"Tipo de cuenta y herramientas"**
   (o "Cuenta").
3. Pulsa **"Cambiar a cuenta profesional"**.
4. Elige la categoría que prefieras (ej. "Servicio de software").
5. Cuando pregunte el tipo, elige **"Empresa"** (Business).
   ⚠️ Importante: **Empresa**, no "Creador" — la API de publicación necesita
   una cuenta de tipo Empresa.

### 2.3 — Vincular el Instagram con la Página de Facebook
Durante el paso anterior Instagram suele ofrecer conectar una Página de Facebook
→ elige la Página **ByteNova** que creaste en la Parte 1.

Si no lo ofreció, hazlo manual:
1. Instagram → Perfil → ☰ → **Configuración** → **"Centro de cuentas"**.
2. **"Cuentas"** → **"Agregar cuentas"** → agrega la Página de Facebook ByteNova.

### 2.4 — Verificar que quedó vinculado
En el computador, entra a la **Página de Facebook ByteNova** → **Configuración**
→ busca **"Cuentas vinculadas"** o **"Instagram"** → debe aparecer tu cuenta de
Instagram conectada.

✅ Al terminar tienes: Página de Facebook **ByteNova** + Instagram **Empresa**
vinculados entre sí.

---

## PARTE 3A — Conectar LinkedIn

Esto crea una "app de desarrollador" de LinkedIn y autoriza a JARVIS a publicar
en tu perfil personal. Es gratis. Lo haces una sola vez.

### Paso 1 — Crear una Página de empresa en LinkedIn (si no la tienes)

LinkedIn **obliga** a que toda app de desarrollador esté asociada a una Página de
LinkedIn. No es donde se publica (los posts van a tu perfil personal) — es solo un
requisito. Si no tienes Página de ByteNova en LinkedIn:

1. En linkedin.com, arriba a la derecha, el ícono de cuadritos **"Para empresas"**
   → abajo, **"Crear una página de empresa"**.
2. Elige **"Empresa"**.
3. Nombre: `ByteNova` · Sitio web: `https://duvanp11.github.io/bytenova`
   · Sector: `Tecnología de la información y servicios` · Tamaño: `0-1 empleados`.
4. Marca la casilla de verificación y pulsa **Crear página**.

### Paso 2 — Crear la app de desarrollador

1. Entra a **linkedin.com/developers/apps** → **"Create app"**.
2. **App name:** `ByteNova Publisher`
3. **LinkedIn Page:** escribe `ByteNova` y selecciona tu Página.
4. **App logo:** sube el logo de ByteNova.
5. Acepta el acuerdo legal → **Create app**.

### Paso 3 — Verificar la app

LinkedIn pide confirmar que de verdad eres dueño de esa Página.
- En la pestaña **"Settings"** de la app verás un botón **"Verify"**.
- Genera el enlace de verificación y ábrelo (tú eres admin de la Página, así que
  solo tienes que confirmar). La app queda verificada.

### Paso 4 — Activar los permisos (Products)

En la pestaña **"Products"** de la app, pulsa **"Request access"** en estos dos.
Son self-service: se aprueban **al instante**.
- **Sign In with LinkedIn using OpenID Connect**
- **Share on LinkedIn**

### Paso 5 — Registrar la URL de redirección

En la pestaña **"Auth"**, sección **"OAuth 2.0 settings"**:
- En **"Authorized redirect URLs for your app"** agrega, exactamente:

  ```
  http://localhost:8765/callback
  ```
- Guarda. (Tiene que ser idéntico — sin barra al final, con `http` no `https`.)

### Paso 6 — Copiar las credenciales

En esa misma pestaña **"Auth"**, arriba, están **"Client ID"** y
**"Primary Client Secret"**. Cópialos en el archivo:

`config/bytenova_social.json` → sección `"linkedin"` → campos `client_id`
y `client_secret`.

### Paso 7 — Conectar (correr el script una vez)

Abre una terminal en la carpeta del proyecto y ejecuta:

```
.venv\Scripts\python.exe setup_linkedin.py
```

Se abre LinkedIn en el navegador → pulsa **"Allow"** / **"Permitir"** → la
terminal dirá **"LinkedIn conectado"**. El token se guarda solo y dura ~60 días.

✅ Con esto LinkedIn queda listo. JARVIS ya puede publicar ahí.

---

## PARTE 3B — Conectar Instagram/Facebook (pendiente)

Bloqueado por ahora: hay un error en la plataforma de Meta al vincular el
Instagram. Cuando se resuelva, agrego aquí los pasos de la app de Meta.

---

## PARTE 3C — Habilitar la Página ByteNova en LinkedIn (opcional, en paralelo)

Por defecto JARVIS publica en tu **perfil personal** — es lo que más alcance
tiene para un consultor independiente. Si además quieres que pueda publicar en
la **Página de empresa ByteNova**, LinkedIn exige aprobar un producto extra.

1. Entra a tu app: linkedin.com/developers/apps → **ByteNova Publisher**.
2. Pestaña **"Products"** → busca **"Community Management API"** →
   **"Request access"**.
3. Llena el formulario que aparece. Responde honesto y simple:
   - **Uso:** publicar contenido de marketing propio en la Página de empresa
     ByteNova.
   - **No** es una herramienta para terceros ni para clientes.
4. Envía la solicitud. **LinkedIn la revisa a mano** — puede tardar de días a
   un par de semanas, y la aprobación no está garantizada.
5. Cuando te llegue la respuesta de LinkedIn, **avísame**: actualizo
   `setup_linkedin.py` para reconectar con los permisos de la Página y dejo el
   publicador apuntando ahí (campo `target` en `config/bytenova_social.json`).

Mientras tanto seguimos publicando en tu perfil personal — ese canal ya
funciona y, para tu caso, rinde mejor.

---

## Estado

- [x] Parte 1 — Página de Facebook
- [x] Parte 2 — Instagram Business vinculado
- [x] Parte 3A — LinkedIn (perfil personal) — conectado y funcionando
- [ ] Parte 3B — Instagram/Facebook (esperando que Meta arregle el error)
- [ ] Parte 3C — Página ByteNova en LinkedIn (opcional — esperando aprobación)

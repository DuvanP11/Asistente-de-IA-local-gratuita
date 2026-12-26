// Flux en el celular: el mismo programa sin servidor. Atiende las peticiones de app.js dentro del
// navegador, guarda todo en este dispositivo (IndexedDB) y habla directamente con cada proveedor.
(() => {
  'use strict';
  const AQUI = document.currentScript.src;
  const PROVEEDORES = {
    gemini: { nombre: 'Gemini', base: 'https://generativelanguage.googleapis.com/v1beta/openai', modelos: ['gemini-3.5-flash-lite', 'gemini-3.1-flash-lite', 'gemini-3.8-flash'], presupuesto: 400000, max: 16384, prueba: '/models', claves: 'https://aistudio.google.com/apikey' },
    mistral: { nombre: 'Mistral', base: 'https://api.mistral.ai/v1', modelos: ['mistral-small-latest', 'mistral-medium-latest'], presupuesto: 200000, max: 8192, prueba: '/models', claves: 'https://console.mistral.ai/api-keys' },
    groq: { nombre: 'Groq', base: 'https://api.groq.com/openai/v1', modelos: ['openai/gpt-oss-20b', 'openai/gpt-oss-120b'], presupuesto: 14000, max: 2048, prueba: '/models', claves: 'https://console.groq.com/keys' },
    openrouter: { nombre: 'OpenRouter', base: 'https://openrouter.ai/api/v1', modelos: ['openrouter/free'], presupuesto: 200000, max: 8192, prueba: '/key', claves: 'https://openrouter.ai/settings/keys' },
  };
  const CLAUDE = { 'claude-opus-5-6': 'Claude Opus 5.6', 'claude-sonnet-5-6': 'Claude Sonnet 5.6', 'claude-haiku-5-5': 'Claude Haiku 5.5' };
  const SISTEMA = 'Eres Flux, el asistente personal hecho por Fluxa. Responde en español, claro y directo, salvo que te escriban en otro idioma. Si no sabes algo o no pudiste comprobarlo, dilo. No tienes acceso a internet. Usa «recordar» solo cuando la persona pida guardar un dato; nunca guardes contraseñas ni claves.';
  const RECORDAR = [{ type: 'function', function: { name: 'recordar', description: 'Guarda un dato duradero sobre la persona cuando pida recordarlo.', parameters: { type: 'object', required: ['texto'], properties: { texto: { type: 'string', description: 'El dato, en una frase corta' } } } } }];

  /* ---- almacén ---- */
  const abierta = new Promise((ok, mal) => {
    const p = indexedDB.open('flux', 1);
    p.onupgradeneeded = () => { p.result.createObjectStore('chats', { keyPath: 'id', autoIncrement: true }); p.result.createObjectStore('ajustes'); };
    p.onsuccess = () => ok(p.result); p.onerror = () => mal(p.error);
  });
  const tx = async (tienda, modo, f) => {
    const t = (await abierta).transaction(tienda, modo), r = f(t.objectStore(tienda));
    return new Promise((ok, mal) => { t.oncomplete = () => ok(r && r.result); t.onerror = t.onabort = () => mal(t.error); });
  };
  const leer = async (k, defecto) => (await tx('ajustes', 'readonly', (s) => s.get(k))) ?? defecto;
  const fijar = (k, v) => tx('ajustes', 'readwrite', (s) => s.put(v, k));
  const chat = (id) => tx('chats', 'readonly', (s) => s.get(id));
  const guardar = (c) => tx('chats', 'readwrite', (s) => s.put(c));
  const clave = (p) => leer('clave:' + p, '');

  /* ---- proveedores ---- */
  class Fallo extends Error { constructor(m, espera = 0, todo = false) { super(m); this.espera = espera; this.todo = todo; } }
  class Cancelado extends Error {}
  const pausas = new Map(), ahora = () => Date.now() / 1000;
  const hoy = () => 'uso:' + new Date().toLocaleDateString('sv');

  function falloHttp(codigo, texto, espera) {
    const b = texto.toLowerCase();
    if (codigo === 401 || codigo === 403 || (codigo === 400 && b.includes('api key'))) return new Fallo('la clave no es válida o no tiene permiso', 600, true);
    if (codigo === 402) return new Fallo('pide saldo; Flux solo usa lo gratuito', 3600, true);
    if (codigo === 429) return new Fallo('llegó a su límite gratuito', Math.max(5, Number(espera) || (/per.?day/.test(b) ? 3600 : 60)));
    if (codigo === 404) return new Fallo('el modelo ya no está disponible', 3600);
    if (codigo === 413) return new Fallo('la conversación es muy larga para este modelo');
    if (codigo >= 500) return new Fallo('está saturado o no responde', 120);
    return new Fallo(`rechazó la petición (error ${codigo})`);
  }
  function recortar(ms, presupuesto) {
    const inicios = ms.flatMap((m, i) => (m.role === 'user' ? [i] : []));
    for (const i of inicios) if (JSON.stringify(ms.slice(i)).length <= presupuesto) return ms.slice(i);
    throw new Fallo('la conversación es muy larga para este modelo');
  }
  const idCorto = (id) => { // Mistral solo acepta 9 letras o números
    if (/^[a-zA-Z0-9]{9}$/.test(id)) return id;
    let a = 0x811c9dc5, b = 5381;
    for (const c of id) { a = Math.imul(a ^ c.charCodeAt(0), 16777619) >>> 0; b = (Math.imul(b, 33) + c.charCodeAt(0)) >>> 0; }
    return (a.toString(36) + b.toString(36) + '000000000').slice(0, 9);
  };
  function adaptar(ms, pid) {
    return ms.map((m) => {
      const n = Object.fromEntries(Object.entries(m).filter(([k]) => !k.startsWith('_')));
      if (pid === 'mistral' && n.tool_call_id) n.tool_call_id = idCorto(n.tool_call_id);
      if (n.tool_calls) n.tool_calls = n.tool_calls.map(({ extra_content: extra, ...c }, i) => {
        if (pid === 'gemini' && (extra || i === 0)) c.extra_content = extra || { google: { thought_signature: 'skip_thought_signature_validator' } };
        if (pid === 'mistral') c.id = idCorto(c.id);
        return c;
      });
      return n;
    });
  }
  function sumar(llamadas, c) {
    const i = c.index || 0;
    let x = llamadas.findLast((y) => y._i === i);
    if (!x || (c.id && c.id !== x.id)) llamadas.push(x = { _i: i, id: c.id || `llamada_${llamadas.length}_${Date.now()}`, type: 'function', function: { name: '', arguments: '' } });
    x.function.name ||= c.function?.name || '';
    x.function.arguments += c.function?.arguments || '';
    if (c.extra_content) x.extra_content = c.extra_content;
  }
  async function pedir(pid, modelo, ms, emitir, senal) {
    const p = PROVEEDORES[pid], [sistema, ...resto] = ms.map(({ _claude, ...m }) => m);
    const mensajes = adaptar([sistema, ...recortar(resto, p.presupuesto - 2000)], pid);
    const uso = await leer(hoy(), {}); uso[pid] = (uso[pid] || 0) + 1; fijar(hoy(), uso);
    const corte = new AbortController(); let reloj, tarde = false;
    const contar = () => { clearTimeout(reloj); reloj = setTimeout(() => { tarde = true; corte.abort(); }, 30000); };
    const parar = () => corte.abort(); senal.addEventListener('abort', parar);
    const texto = [], llamadas = []; let fin = null;
    try {
      contar();
      const r = await fetch(p.base + '/chat/completions', { method: 'POST', signal: corte.signal, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + await clave(pid) },
        body: JSON.stringify({ model: modelo, stream: true, max_tokens: p.max, messages: mensajes, tools: RECORDAR }) });
      if (!r.ok) throw falloHttp(r.status, await r.text(), r.headers.get('retry-after'));
      const lector = r.body.getReader(), dec = new TextDecoder(); let pend = '', sigue = true;
      while (sigue) {
        const { value, done } = await lector.read(); contar();
        const ls = (pend + dec.decode(value, { stream: !done })).split('\n'); pend = done ? '' : ls.pop();
        for (const l of ls) {
          if (!l.startsWith('data:')) continue;
          const d = l.slice(5).trim(); if (d === '[DONE]') { sigue = false; break; }
          const j = JSON.parse(d);
          if (j.error) throw falloHttp(Number(j.error.code) || 500, JSON.stringify(j.error));
          const op = j.choices?.[0]; if (!op) continue;
          fin = op.finish_reason || fin;
          if (op.delta?.content) { texto.push(op.delta.content); emitir({ t: 'texto', v: op.delta.content }); }
          (op.delta?.tool_calls || []).forEach((c) => sumar(llamadas, c));
        }
        if (done) break;
      }
    } catch (e) {
      if (senal.aborted) throw new Cancelado();
      if (tarde) throw new Fallo('tardó demasiado en responder', 300);
      if (e instanceof Fallo) throw e;
      throw e instanceof SyntaxError ? new Fallo('envió una respuesta que no se entiende', 30) : new Fallo('no se pudo conectar', 15, true);
    } finally { clearTimeout(reloj); senal.removeEventListener('abort', parar); }
    if (!fin) throw new Fallo('cortó la respuesta a la mitad', 15);
    if (fin === 'length' && llamadas.length) throw new Fallo('no alcanzó a terminar la acción');
    if (!llamadas.length && !texto.join('').trim()) throw new Fallo('devolvió una respuesta vacía', 15);
    const m = { role: 'assistant', content: texto.join(''), _modelo: `${p.nombre} · ${modelo}` };
    if (fin === 'length') m._cortado = true;
    if (llamadas.length) m.tool_calls = llamadas.map(({ _i, ...c }) => c);
    return m;
  }
  async function pedirClaude(modelo, ms, emitir, senal) {
    const { responder: conSdk } = await import('./claude.js');
    try { return await conSdk({ clave: await clave('claude'), modelo, nombres: CLAUDE, mensajes: [ms[0], ...recortar(ms.slice(1), 300000)], herramientas: RECORDAR, emitir, senal }); }
    catch (e) { if (senal.aborted) throw new Cancelado(); throw e instanceof Fallo ? e : new Fallo(e.flux || 'no se pudo conectar'); }
  }

  // Igual que en el computador: si uno no empieza a contestar en 4 s, se pregunta también al siguiente.
  async function responder(ms, emitir, senal) {
    const elegido = await leer('proveedor', 'auto'), problemas = [], turnos = [];
    let hayClave = false;
    if (elegido.startsWith('claude/')) { hayClave = !!(await clave('claude')); if (hayClave) turnos.push(['claude', elegido.slice(7)]); }
    else for (const pid of PROVEEDORES[elegido] ? [elegido] : Object.keys(PROVEEDORES)) {
      if (!await clave(pid)) continue;
      hayClave = true;
      for (const m of PROVEEDORES[pid].modelos) {
        const [hasta, motivo] = pausas.get(pid + m) || [0];
        if (hasta > ahora()) problemas.push(`${PROVEEDORES[pid].nombre}: ${motivo}`); else turnos.push([pid, m]);
      }
    }
    if (!hayClave) throw new Error(elegido === 'auto' ? 'Falta una clave gratuita. Abre la guía de conexión para empezar.' : 'El modelo elegido no tiene clave. Agrégala en Ajustes o elige Automático.');
    return new Promise((ok, mal) => {
      const vivos = new Map(); let sig = 0, ganador = null, reloj, listo = false; const fuera = new Set();
      const cerrar = (f, x) => { if (listo) return; listo = true; clearTimeout(reloj); vivos.forEach((a) => a.abort()); f(x); };
      senal.addEventListener('abort', () => cerrar(mal, new Cancelado()));
      const ganar = (n) => {
        if (ganador != null) return;
        ganador = n; clearTimeout(reloj);
        for (const [o, a] of [...vivos]) if (o !== n) { vivos.delete(o); a.abort(); if (o < n) pausas.set(turnos[o].join(''), [ahora() + 180, 'está lento']); }
      };
      const lanzar = () => {
        clearTimeout(reloj); if (listo || ganador != null) return;
        while (sig < turnos.length && fuera.has(turnos[sig][0])) sig++;
        if (sig >= turnos.length) { if (!vivos.size) cerrar(mal, new Error(elegido === 'auto' ? 'Ningún modelo gratuito está disponible ahora. ' + [...new Set(problemas)].join('. ') + '.' : [...new Set(problemas)].join('. ') + '. Prueba de nuevo o elige Automático debajo del mensaje.')); return; }
        const n = sig++, [pid, modelo] = turnos[n], a = new AbortController(); vivos.set(n, a);
        reloj = setTimeout(lanzar, 4000);
        const suyo = (e) => { if (vivos.has(n)) { ganar(n); emitir(e); } };
        (pid === 'claude' ? pedirClaude(modelo, ms, suyo, a.signal) : pedir(pid, modelo, ms, suyo, a.signal)).then((m) => { if (vivos.has(n)) { ganar(n); cerrar(ok, m); } }, (e) => {
          if (!vivos.delete(n) || listo) return;
          const f = e instanceof Fallo ? e : new Fallo('falló', 30), nombre = PROVEEDORES[pid]?.nombre || 'Claude';
          problemas.push(`${nombre}: ${f.message}`);
          if (f.todo) fuera.add(pid);
          if (f.espera) for (const m of f.todo ? PROVEEDORES[pid].modelos : [modelo]) pausas.set(pid + m, [ahora() + f.espera, f.message]);
          if (ganador === n || !vivos.size) { emitir({ t: 'relevo', texto: `${nombre} ${f.message}.` + (sig < turnos.length ? ' Pruebo con otro modelo…' : '') }); ganador = null; lanzar(); }
        });
      };
      lanzar();
    });
  }

  /* ---- turno de conversación ---- */
  const turnos = new Map();
  async function correr(c, texto, turno, emitir) {
    c.mensajes.push({ role: 'user', content: texto }); c.tocada = Date.now(); await guardar(c);
    let parcial = '';
    const em = (e) => { if (e.t === 'texto') parcial += e.v; else if (e.t === 'relevo') parcial = ''; emitir(e); };
    try {
      for (let paso = 0; paso < 8; paso++) {
        parcial = '';
        const rec = (await leer('memoria', [])).map((x) => '- ' + x).join('\n').slice(-4000);
        const m = await responder([{ role: 'system', content: SISTEMA + (rec ? '\n\nLo que la persona te pidió recordar:\n' + rec : '') }, ...c.mensajes], em, turno.corte.signal);
        emitir({ t: 'mensaje', modelo: m._modelo, cortado: !!m._cortado });
        const res = [];
        for (const l of m.tool_calls || []) res.push(await usar(l, turno, emitir));
        c.mensajes.push(m, ...res); c.tocada = Date.now(); await guardar(c);
        if (!res.length) return;
        if (turno.corte.signal.aborted) throw new Cancelado();
      }
    } catch (e) {
      if (!(e instanceof Cancelado)) return emitir({ t: 'error', v: e.message });
      if (parcial.trim()) { c.mensajes.push({ role: 'assistant', content: parcial, _cortado: true }); await guardar(c); }
      emitir({ t: 'aviso', v: 'Detenido.' });
    }
  }
  async function usar(l, turno, emitir) {
    let salida, ok = false, dato = '';
    try {
      dato = String(JSON.parse(l.function.arguments || '{}').texto || '').replace(/\s+/g, ' ').trim().slice(0, 300);
      if (l.function.name !== 'recordar' || !dato) throw 0;
      emitir({ t: 'paso', id: l.id, nombre: 'recordar', que: dato });
      const id = crypto.randomUUID();
      const si = await new Promise((r) => { turno.permisos.set(id, r); turno.corte.signal.addEventListener('abort', () => r(false)); emitir({ t: 'permiso', id, tipo: 'memoria', titulo: 'Guardar en la memoria', detalle: dato }); });
      turno.permisos.delete(id);
      if (si) { const m = await leer('memoria', []); if (!m.includes(dato)) await fijar('memoria', [...m, dato]); ok = true; salida = 'Guardado en la memoria.'; } else salida = 'Error: la persona no autorizó esta acción.';
    } catch { salida = 'Error: argumentos inválidos.'; }
    emitir({ t: 'hecho', id: l.id, nombre: 'recordar', ok, salida });
    return { role: 'tool', tool_call_id: l.id, content: salida, _ok: ok };
  }

  /* ---- las mismas rutas que el servidor del computador ---- */
  const memoria = async () => ({ instalado: true, recuerdos: await leer('memoria', []) });
  const rutas = {
    async estado() {
      const uso = await leer(hoy(), {}), modelos = [], opciones = [{ valor: 'auto', nombre: 'Automático', tipo: 'gratis' }], claude = !!(await clave('claude'));
      for (const [id, p] of Object.entries(PROVEEDORES)) {
        const k = !!(await clave(id)), [hasta, motivo] = p.modelos.map((m) => pausas.get(id + m) || [0, '']).reduce((a, b) => (b[0] < a[0] ? b : a)), pausa = Math.max(0, Math.round(hasta - ahora()));
        modelos.push({ id, nombre: p.nombre, clave: k, uso: uso[id] || 0, claves: p.claves, pausa, motivo: pausa ? motivo : '' });
        if (k) opciones.push({ valor: id, nombre: p.nombre, tipo: 'gratis' });
      }
      if (claude) for (const [m, n] of Object.entries(CLAUDE)) opciones.push({ valor: 'claude/' + m, nombre: n, tipo: 'de pago' });
      return { movil: true, version: '0.2.0', modelos, opciones, elegido: await leer('proveedor', 'auto'), claude, tema: await leer('tema', 'auto'), memoria: await memoria(), carpetas: false };
    },
    async conversaciones(d) {
      const q = (d.q || '').toLowerCase();
      return (await tx('chats', 'readonly', (s) => s.getAll())).filter((c) => c.titulo.toLowerCase().includes(q)).sort((a, b) => b.tocada - a.tocada).map(({ id, titulo }) => ({ id, titulo, proyecto: null }));
    },
    async conversacion(d) {
      const c = await chat(Number(d.id)); if (!c) throw new Error('Esa conversación ya no existe.');
      const nombres = {}, mensajes = [];
      for (const m of c.mensajes) {
        if (m.role === 'tool') { mensajes.push({ rol: 'paso', nombre: 'recordar', que: nombres[m.tool_call_id] || '', ok: m._ok, salida: m.content }); continue; }
        for (const l of m.tool_calls || []) try { nombres[l.id] = JSON.parse(l.function.arguments).texto; } catch { /* argumentos rotos */ }
        if (m.content) mensajes.push({ rol: m.role, texto: m.content, modelo: m._modelo || '', cortado: !!m._cortado });
      }
      return { id: c.id, titulo: c.titulo, proyecto: null, mensajes, activo: turnos.has(c.id) };
    },
    async borrar(d) { if (turnos.has(d.id)) throw new Error('Detén la respuesta antes de borrar.'); await tx('chats', 'readwrite', (s) => s.delete(d.id)); return {}; },
    async renombrar(d) { const c = await chat(d.id), t = d.titulo.trim().slice(0, 80); if (!t) throw new Error('Escribe un nombre.'); c.titulo = t; await guardar(c); return {}; },
    async clave(d) {
      const k = d.clave.trim(), p = PROVEEDORES[d.proveedor];
      if (k) {
        if (!/^[\x21-\x7e]+$/.test(k)) throw new Error('La clave tiene caracteres que no corresponden.');
        if (d.proveedor === 'claude') { const e = await (await import('./claude.js')).probar(k); if (e) throw new Error(e); }
        else {
          let r; try { r = await fetch(p.base + p.prueba, { headers: { Authorization: 'Bearer ' + k } }); } catch { throw new Error('No pude conectarme para comprobar la clave. Revisa tu conexión.'); }
          if (!r.ok && r.status !== 429) throw new Error(`${p.nombre} no aceptó la clave (error ${r.status}).`);
        }
      }
      await fijar('clave:' + d.proveedor, k);
      for (const c of [...pausas.keys()]) if (c.startsWith(d.proveedor)) pausas.delete(c);
      const elegido = await leer('proveedor', 'auto');
      if (!k && elegido.split('/')[0] === d.proveedor) await fijar('proveedor', 'auto');
      if (k && d.proveedor === 'claude' && elegido === 'auto' && !(await Promise.all(Object.keys(PROVEEDORES).map(clave))).some(Boolean)) await fijar('proveedor', 'claude/claude-opus-5-6');
      return rutas.estado();
    },
    async tema(d) { await fijar('tema', d.tema); return {}; },
    async proveedor(d) { await fijar('proveedor', d.valor); return rutas.estado(); },
    async olvidar(d) { await fijar('memoria', (await leer('memoria', [])).filter((x) => x !== d.texto)); return memoria(); },
    async abrir(d) { if (/^https?:/.test(d.url)) window.open(d.url, '_blank', 'noopener'); return {}; },
    async detener(d) { turnos.get(d.id)?.corte.abort(); return {}; },
    async permiso(d) { const r = turnos.get(d.conv)?.permisos.get(d.id); if (!r) throw new Error('Esa solicitud ya no está activa.'); r(d.ok === true); return {}; },
    async chat(d) {
      let c = d.id == null ? null : await chat(d.id);
      if (!c) { c = { titulo: d.texto.replace(/\s+/g, ' ').slice(0, 60), mensajes: [], tocada: Date.now() }; c.id = await tx('chats', 'readwrite', (s) => s.add(c)); }
      if (turnos.has(c.id)) throw new Error('Flux todavía está respondiendo en este chat.');
      const turno = { corte: new AbortController(), permisos: new Map() }, cod = new TextEncoder(); turnos.set(c.id, turno);
      return new Response(new ReadableStream({ async start(s) {
        const emitir = (e) => s.enqueue(cod.encode(JSON.stringify(e) + '\n'));
        emitir({ t: 'inicio', id: c.id });
        try { await correr(c, d.texto, turno, emitir); } catch { emitir({ t: 'error', v: 'No se pudo guardar en este dispositivo.' }); }
        turnos.delete(c.id); s.close();
      } }));
    },
  };
  window.fluxFetch = async (url, op) => {
    const u = new URL(url, location.href), d = op ? JSON.parse(op.body) : Object.fromEntries(u.searchParams);
    try { const r = await rutas[u.pathname.split('/api/')[1]](d); return r instanceof Response ? r : new Response(JSON.stringify(r)); }
    catch (e) { return new Response(JSON.stringify({ error: e.message || 'Algo falló' }), { status: 400 }); }
  };
  if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register(new URL('sw.js', AQUI));
  navigator.storage?.persist?.();
})();

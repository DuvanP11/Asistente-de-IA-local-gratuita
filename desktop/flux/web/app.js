'use strict';
const $ = (s, r = document) => r.querySelector(s);
const el = (tag, props = {}, ...hijos) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...hijos.filter((h) => h != null));
  return n;
};
const hilo = $('#hilo');
let actual = null, proyecto = null, estado = null, viendo = 0;
const vivos = new Map(); // id de conversación con un turno en curso

async function api(ruta, datos) {
  const r = await fetch('/api/' + ruta, datos && {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(datos) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Algo falló');
  return j;
}

/* ---- Markdown mínimo: todo se crea como nodos de texto, nunca como HTML ---- */
function enLinea(texto) {
  const f = document.createDocumentFragment();
  const re = /`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>)]+)/g;
  let p = 0, m;
  while ((m = re.exec(texto))) {
    f.append(texto.slice(p, m.index));
    if (m[1]) f.append(el('code', { textContent: m[1] }));
    else if (m[2]) f.append(el('strong', {}, enLinea(m[2])));
    else f.append(el('a', { href: m[4] || m[5], textContent: m[3] || m[5], title: m[4] || m[5] }));
    p = re.lastIndex;
  }
  f.append(texto.slice(p));
  return f;
}
function codigo(texto) {
  const b = el('button', { className: 'b copia', type: 'button', textContent: 'Copiar' });
  b.onclick = async () => { await navigator.clipboard.writeText(texto); b.textContent = 'Copiado'; setTimeout(() => (b.textContent = 'Copiar'), 1500); };
  return el('div', { className: 'bloque' }, el('pre', {}, el('code', { textContent: texto })), b);
}
function markdown(texto) {
  const f = document.createDocumentFragment(), ls = texto.split('\n');
  const celdas = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
  const especial = /^\s*(```|#{1,6} |[-*+] |\d+[.)] |\|)/;
  for (let i = 0; i < ls.length;) {
    let l = ls[i], m;
    if (/^\s*```/.test(l)) {
      const c = [];
      for (i++; i < ls.length && !/^\s*```\s*$/.test(ls[i]); i++) c.push(ls[i]);
      i++; f.append(codigo(c.join('\n')));
    } else if ((m = l.match(/^#{1,6} (.*)/))) { f.append(el('h3', {}, enLinea(m[1]))); i++; }
    else if (/^\s*([-*+]|\d+[.)]) /.test(l)) {
      const num = /^\s*\d/.test(l), lista = el(num ? 'ol' : 'ul');
      if (num) lista.start = parseInt(l, 10);
      for (; i < ls.length && (m = ls[i].match(/^\s*([-*+]|\d+[.)]) (.*)/)) && /\d/.test(m[1]) === num; i++) lista.append(el('li', {}, enLinea(m[2])));
      f.append(lista);
    } else if (/^\s*\|/.test(l) && /^\s*\|?[\s:|-]+$/.test(ls[i + 1] || '')) {
      const t = el('table', {}, el('tr', {}, ...celdas(l).map((c) => el('th', {}, enLinea(c)))));
      for (i += 2; i < ls.length && /^\s*\|/.test(ls[i]); i++) t.append(el('tr', {}, ...celdas(ls[i]).map((c) => el('td', {}, enLinea(c)))));
      f.append(t);
    } else if (!l.trim()) i++;
    else {
      const p = [l];
      for (i++; i < ls.length && ls[i].trim() && !especial.test(ls[i]); i++) p.push(ls[i]);
      const n = el('p');
      p.forEach((x, k) => { if (k) n.append(el('br')); n.append(enLinea(x)); });
      f.append(n);
    }
  }
  return f;
}

/* ---- piezas del hilo ---- */
const NOMBRES = { listar: 'Listó', leer: 'Leyó', buscar: 'Buscó', editar: 'Editó', escribir: 'Escribió', ejecutar: 'Ejecutó', recordar: 'Recordó', buscar_notas: 'Buscó en tus notas' };
const deFlux = (texto, modelo, cortado) => {
  const n = el('div', { className: 'flux' }, markdown(texto));
  if (modelo || cortado) n.append(el('div', { className: 'modelo', textContent: [modelo, cortado && 'respuesta incompleta'].filter(Boolean).join(' · ') }));
  return n;
};
function paso(p) {
  const n = el('details', { className: p.ok === false ? 'fallo' : '' },
    el('summary', {}, el('b', { textContent: p.ok == null ? 'Trabajando: ' : p.ok ? (NOMBRES[p.nombre] || p.nombre) + ' ' : 'No se hizo: ' }), p.que || p.nombre));
  if (p.salida) n.append(el('pre', { textContent: p.salida }));
  return n;
}
function detalle(tipo, texto) {
  const pre = el('pre');
  if (tipo !== 'cambio') pre.textContent = texto;
  else texto.split('\n').forEach((l) => pre.append(el('span', { className: /^\+/.test(l) ? 'mas' : /^-/.test(l) ? 'menos' : '', textContent: l + '\n' })));
  return pre;
}
function permiso(e, conv) {
  const caja = el('div', { className: 'permiso' }, el('h2', { textContent: '¿Permites esta acción? ' + e.titulo }), detalle(e.tipo, e.detalle));
  if (e.tipo === 'comando') caja.append(el('p', { className: 'nota', textContent: 'Un comando puede cambiar cosas fuera del proyecto. Léelo antes de permitirlo.' }));
  const decidir = async (ok) => { caja.querySelectorAll('button').forEach((b) => (b.disabled = true)); try { await api('permiso', { conv, id: e.id, ok }); } catch { /* ya terminó */ } caja.remove(); $('#texto').focus(); };
  caja.append(el('div', { className: 'fila' },
    el('button', { className: 'b', textContent: 'No permitir', onclick: () => decidir(false) }),
    el('button', { className: 'b b-lleno', textContent: 'Permitir una vez', onclick: () => decidir(true) })));
  return caja;
}
function vacio() {
  const hay = estado && (estado.elegido !== 'auto' || estado.modelos.some((m) => m.clave));
  const n = el('div', { className: 'vacio' },
    el('h2', { textContent: !hay ? 'Conecta un modelo gratuito para empezar' : proyecto ? '¿Qué hacemos en ' + proyecto.split(/[\\/]/).pop() + '?' : '¿En qué te ayudo?' }),
    el('p', { textContent: !hay ? 'La de Gemini es gratis y se crea con tu cuenta de Google. También puedes usar Claude u Ollama desde Ajustes.' : proyecto ? 'FluxCode puede leer esta carpeta y te pide permiso antes de cada cambio o comando. Lo que lea se envía al modelo que elijas.' : 'Pregunta, redacta o resume. Pídele que recuerde algo y lo tendrá en cuenta en los próximos chats.' }));
  if (hay && !estado.memoria.instalado) n.append(faltaObsidian());
  if (!hay) n.append(el('button', { className: 'b b-lleno', textContent: 'Agregar clave', onclick: abrirAjustes }));
  return n;
}
const faltaObsidian = () => el('div', { className: 'permiso' }, el('h2', { textContent: 'Falta Obsidian para que Flux tenga memoria' }),
  el('p', { textContent: 'Flux guarda lo que recuerda en una nota de Obsidian. Es gratis. Instálalo y Flux se conecta solo.' }),
  el('div', { className: 'fila' }, el('a', { className: 'b b-lleno', href: estado.memoria.descarga, textContent: 'Descargar Obsidian' })));
const abajo = () => hilo.scrollHeight - hilo.scrollTop - hilo.clientHeight < 120;
function poner(n) { const s = abajo(); $('.vacio', hilo)?.remove(); hilo.append(n); if (s) hilo.scrollTop = hilo.scrollHeight; return n; }

/* ---- navegación ---- */
function cabecera(titulo) {
  $('#titulo').textContent = titulo;
  $('#proyecto').hidden = !proyecto; $('#proyecto').textContent = proyecto ? 'FluxCode · ' + proyecto : ''; $('#proyecto').title = proyecto || '';
  const ocupado = vivos.has(actual);
  $('#enviar').hidden = ocupado; $('#detener').hidden = !ocupado;
  document.querySelectorAll('.conv').forEach((c) => c.classList.toggle('activa', Number(c.dataset.id) === actual));
}
function nuevo(ruta = null) { viendo++; actual = null; proyecto = ruta; hilo.replaceChildren(vacio()); cabecera(ruta ? 'Nuevo trabajo' : 'Nuevo chat'); menu(false); $('#texto').focus(); }
async function abrir(id) {
  const v = ++viendo, c = await api('conversacion?id=' + id);
  if (v !== viendo) return;
  actual = id; proyecto = c.proyecto;
  hilo.replaceChildren(...c.mensajes.map((m) => m.rol === 'user' ? el('div', { className: 'yo', textContent: m.texto }) : m.rol === 'paso' ? paso(m) : deFlux(m.texto, m.modelo, m.cortado)));
  const vivo = vivos.get(id);
  if (vivo) hilo.append(...vivo.nodos);
  cabecera(c.titulo); menu(false); hilo.scrollTop = hilo.scrollHeight;
}
async function listar() {
  const cs = await api('conversaciones?q=' + encodeURIComponent($('#filtro').value));
  $('#lista').replaceChildren(...cs.map((c) => {
    const abre = el('button', { className: 'abre', title: c.titulo, onclick: () => abrir(c.id).catch(fallo), ondblclick: () => renombrar(c) }, c.titulo);
    if (c.proyecto) abre.append(el('small', { textContent: 'FluxCode · ' + c.proyecto.split(/[\\/]/).pop() }));
    const n = el('div', { className: 'conv' + (c.id === actual ? ' activa' : '') }, abre, el('button', { className: 'quita', textContent: '✕', ariaLabel: 'Borrar ' + c.titulo, onclick: () => borrar(c) }));
    n.dataset.id = c.id; return n;
  }));
  if (!cs.length) $('#lista').append(el('p', { className: 'nota', textContent: $('#filtro').value ? 'Sin resultados.' : 'Tus chats aparecerán aquí.' }));
}
function preguntar(titulo, texto, valor) {
  const d = $('#pregunta'), i = $('input', d);
  $('h2', d).textContent = titulo; $('p', d).textContent = texto; i.hidden = valor == null; i.value = valor || '';
  d.returnValue = 'no'; d.showModal();
  return new Promise((ok) => (d.onclose = () => ok(d.returnValue === 'si' ? (valor == null ? true : i.value) : null)));
}
async function borrar(c) {
  if (!await preguntar('¿Borrar este chat?', '«' + c.titulo + '» se borrará de este equipo.')) return;
  try { await api('borrar', { id: c.id }); if (actual === c.id) nuevo(); listar(); } catch (e) { fallo(e); }
}
async function renombrar(c) {
  const t = await preguntar('Cambiar nombre', '', c.titulo);
  if (t) try { await api('renombrar', { id: c.id, titulo: t }); if (actual === c.id) $('#titulo').textContent = t; listar(); } catch (e) { fallo(e); }
}
const fallo = (e) => poner(el('div', { className: 'aviso-hilo error', textContent: e.message }));
const menu = (v) => { document.body.classList.toggle('con-menu', v); $('#menu').setAttribute('aria-expanded', v); };

/* ---- enviar ---- */
async function enviar(texto) {
  const turno = { nodos: [] }, vista = viendo;
  let id = actual;
  const visible = () => (id != null && actual === id) || (id == null && viendo === vista);
  const pon = (n) => { turno.nodos.push(n); if (visible()) poner(n); return n; };
  const quita = (n) => { turno.nodos = turno.nodos.filter((x) => x !== n); n.remove(); };
  let parcial = '', nodo = null, pintar = 0;
  const pasos = new Map(), espera = el('div', { className: 'aviso-hilo', textContent: 'Pensando…' });
  const dibuja = () => { pintar = 0; if (nodo) { const s = abajo(); nodo.replaceChildren(markdown(parcial)); if (s && visible()) hilo.scrollTop = hilo.scrollHeight; } };
  $('#enviar').disabled = true;
  try {
    const r = await fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, texto, proyecto }) });
    if (!r.ok) throw new Error((await r.json()).error);
    $('#texto').value = ''; alto();
    pon(el('div', { className: 'yo', textContent: texto })); pon(espera); hilo.scrollTop = hilo.scrollHeight;
    const lector = r.body.pipeThrough(new TextDecoderStream()).getReader();
    let resto = '';
    for (;;) {
      const { value, done } = await lector.read();
      if (done) break;
      const lineas = (resto + value).split('\n'); resto = lineas.pop();
      for (const l of lineas) {
        const e = JSON.parse(l);
        if (e.t === 'inicio') { const v = visible(); id = e.id; vivos.set(id, turno); if (v) { actual = id; cabecera($('#titulo').textContent.startsWith('Nuevo') ? texto.slice(0, 60) : $('#titulo').textContent); } listar(); }
        else if (e.t === 'texto') { espera.hidden = true; if (!nodo) { parcial = ''; nodo = pon(el('div', { className: 'flux' })); } parcial += e.v; if (!pintar) pintar = requestAnimationFrame(dibuja); }
        else if (e.t === 'relevo') { if (nodo) { quita(nodo); nodo = null; } pon(el('div', { className: 'aviso-hilo', textContent: e.texto })); }
        else if (e.t === 'mensaje') { if (nodo) { cancelAnimationFrame(pintar); pintar = 0; nodo.replaceChildren(...deFlux(parcial, e.modelo, e.cortado).childNodes); nodo = null; } espera.hidden = false; }
        else if (e.t === 'paso') pasos.set(e.id, pon(paso(e)));
        else if (e.t === 'permiso') { const c = pon(permiso(e, id)); espera.hidden = true; $('button', c).focus(); }
        else if (e.t === 'hecho') { const n = paso(e), v = pasos.get(e.id); if (v) { n.querySelector('summary').lastChild.textContent = v.querySelector('summary').lastChild.textContent; turno.nodos[turno.nodos.indexOf(v)] = n; v.replaceWith(n); } else pon(n); espera.hidden = false; }
        else if (e.t === 'aviso' || e.t === 'error') pon(el('div', { className: 'aviso-hilo' + (e.t === 'error' ? ' error' : ''), textContent: e.v }));
        if (visible() && !espera.hidden && espera.isConnected) hilo.append(espera);
      }
    }
    if (nodo) dibuja();
  } catch (e) { if (visible()) fallo(e); }
  finally {
    turno.nodos.filter((n) => n.className === 'permiso').forEach(quita); quita(espera);
    vivos.delete(id); $('#enviar').disabled = false; cabecera($('#titulo').textContent);
    refrescar(); listar(); if (visible()) $('#texto').focus();
  }
}

/* ---- ajustes ---- */
const tiempo = (s) => s > 3600 ? Math.ceil(s / 3600) + ' h' : s > 60 ? Math.ceil(s / 60) + ' min' : s + ' s';
const situacion = (m) => !m.clave ? 'Sin clave' : m.pausa ? `En pausa ${tiempo(m.pausa)}: ${m.motivo}` : `Listo · ${m.uso} ${m.uso === 1 ? 'petición' : 'peticiones'} hoy`;
async function refrescar() {
  estado = await api('estado'); document.documentElement.dataset.tema = estado.tema;
  const sel = $('#proveedor'), hay = estado.opciones.some((o) => o.valor === estado.elegido);
  if (document.activeElement !== sel) {
    sel.replaceChildren(...estado.opciones.map((o) => el('option', { value: o.valor, textContent: `${o.nombre} · ${o.tipo}` })));
    if (!hay) sel.append(el('option', { value: estado.elegido, textContent: estado.elegido.split('/').pop() + ' · no disponible' }));
    sel.value = estado.elegido;
  }
  sel.hidden = estado.opciones.length < 2;
  const conClave = estado.modelos.filter((x) => x.clave);
  $('#estado').textContent = estado.elegido !== 'auto' ? '' : !conClave.length ? 'Falta una clave gratuita' : conClave.every((x) => x.pausa) ? 'Modelos en pausa' : '';
}
function pintarAjustes() {
  const caja = (m, titulo, texto, crear) => {
    const campo = el('input', { type: 'password', autocomplete: 'off', placeholder: m.clave ? 'Pega otra clave para cambiarla' : 'Pega tu clave', ariaLabel: 'Clave de ' + m.nombre });
    const err = el('div', { className: 'error', role: 'alert' }), guarda = el('button', { className: 'b', textContent: 'Guardar' });
    const mandar = async (clave) => { guarda.disabled = true; err.textContent = ''; try { estado = await api('clave', { proveedor: m.id, clave }); pintarAjustes(); refrescar(); if (!actual) hilo.replaceChildren(vacio()); } catch (e) { err.textContent = e.message; guarda.disabled = false; } };
    const f = el('form', { onsubmit: (e) => { e.preventDefault(); if (campo.value.trim()) mandar(campo.value); } }, campo, guarda);
    if (m.clave) f.append(el('button', { type: 'button', className: 'b b-mal', textContent: 'Quitar', onclick: () => mandar('') }));
    return el('div', { className: 'clave' }, el('p', {}, el('b', { textContent: titulo }), el('span', { className: 'ficha', textContent: texto })), f, err, el('a', { href: m.claves, textContent: crear }));
  };
  $('#claves').replaceChildren(...estado.modelos.map((m, i) => caja(m, `${i + 1}. ${m.nombre}`, situacion(m), 'Crear clave gratuita')));
  $('#claude').replaceChildren(caja({ id: 'claude', nombre: 'Claude', clave: estado.claude, claves: 'https://platform.claude.com/settings/keys' }, 'Clave de Claude', estado.claude ? 'Lista' : 'Sin clave', 'Crear clave en Claude Console'));
  const locales = estado.opciones.filter((o) => o.tipo === 'Ollama');
  $('#ollama').replaceChildren(el('p', { className: 'nota', textContent: locales.length ? `Conectado: ${locales.map((o) => o.nombre).join(', ')}. Elige uno junto al mensaje.` : 'No veo modelos de Ollama. Instálalo, ábrelo y descarga un modelo; aparecerá solo junto al mensaje. No necesita clave.' }),
    el('p', { className: 'nota', textContent: 'Los modelos descargados corren en tu equipo: son privados, pero gastan disco y RAM.' }),
    locales.length ? '' : el('a', { href: 'https://ollama.com/download', textContent: 'Descargar Ollama' }));
  pintarMemoria();
  $('#tema').value = estado.tema; $('#version').textContent = `Flux ${estado.version} · Hecho por Fluxa`;
}
function pintarMemoria() {
  const m = estado.memoria, caja = $('#memoria');
  if (!m.instalado) return caja.replaceChildren(faltaObsidian());
  const nombre = (r) => r.split(/[\\/]/).pop();
  const elige = el('select', { ariaLabel: 'Bóveda de Obsidian', onchange: async () => { try { estado.memoria = await api('boveda', { ruta: elige.value }); } catch (e) { fallo(e); } pintarMemoria(); } },
    ...[...new Set([m.boveda, ...m.bovedas])].map((r) => el('option', { value: r, textContent: nombre(r), title: r })));
  elige.value = m.boveda;
  caja.replaceChildren(el('p', { className: 'nota', textContent: 'Conectada con Obsidian. Los recuerdos están en la nota Flux/Memoria de esta bóveda:' }), elige,
    m.registrada ? '' : el('p', { className: 'nota', textContent: 'Para verla en Obsidian, elige «Abrir carpeta como bóveda» y selecciona ' + m.boveda }),
    ...(m.recuerdos.length ? m.recuerdos.map((r) => el('div', { className: 'recuerdo' }, el('span', { textContent: r }),
    el('button', { className: 'b b-plano b-mal', textContent: 'Olvidar', onclick: async () => { estado.memoria = await api('olvidar', { texto: r }); pintarMemoria(); } }))) : [el('p', { className: 'nota', textContent: 'Flux no recuerda nada todavía. En un chat, escribe «recuerda que…».' })]));
}
async function abrirAjustes() { await refrescar(); pintarAjustes(); $('#ajustes').showModal(); }

/* ---- eventos ---- */
const texto = $('#texto'), alto = () => { texto.style.height = 'auto'; texto.style.height = texto.scrollHeight + 2 + 'px'; };
texto.oninput = alto;
texto.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('#redactar').requestSubmit(); } };
$('#redactar').onsubmit = (e) => { e.preventDefault(); if (texto.value.trim() && !vivos.has(actual) && !$('#enviar').disabled) enviar(texto.value.trim()); };
$('#detener').onclick = () => api('detener', { id: actual });
$('#nuevo').onclick = () => nuevo();
$('#nuevoCodigo').onclick = async () => {
  try {
    const ruta = estado.carpetas ? '' : await preguntar('Abrir proyecto', 'Escribe la ruta de la carpeta.', '');
    if (ruta == null) return;
    const r = await api('carpeta', { ruta }); if (r.ruta) nuevo(r.ruta);
  } catch (e) { fallo(e); }
};
$('#filtro').oninput = listar; $('#menu').onclick = () => menu(!document.body.classList.contains('con-menu'));
$('#abrirAjustes').onclick = $('#estado').onclick = abrirAjustes;
$('[data-cerrar]').onclick = () => $('#ajustes').close();
$('#proveedor').onchange = async (e) => { e.target.blur(); try { await api('proveedor', { valor: e.target.value }); } catch (x) { fallo(x); } refrescar(); };
$('#proveedor').onpointerdown = () => refrescar();
$('#tema').onchange = async (e) => { await api('tema', { tema: e.target.value }); refrescar(); };
document.addEventListener('click', (e) => { const a = e.target.closest('a[href^="http"]'); if (a) { e.preventDefault(); api('abrir', { url: a.href }); } });
document.addEventListener('keydown', (e) => { if (e.ctrlKey && e.key.toLowerCase() === 'n') { e.preventDefault(); nuevo(); } });
// Mientras falte Obsidian, revisar si ya se instaló para conectarlo sin que la persona haga nada más.
setInterval(async () => {
  if (!estado || estado.memoria.instalado) return;
  await refrescar();
  if (estado.memoria.instalado) { pintarMemoria(); if (!actual && $('.vacio')) hilo.replaceChildren(vacio()); }
}, 5000);
refrescar().then(() => nuevo()).then(listar);

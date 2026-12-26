// Claude con el SDK oficial. La clave es de la propia persona y no sale de su dispositivo más que hacia Anthropic.
import Anthropic from '@anthropic-ai/sdk';

const cliente = (clave) => new Anthropic({ apiKey: clave, dangerouslyAllowBrowser: true, maxRetries: 1, timeout: 120000 });
const id = (x) => x.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 64);
const args = (t) => { try { const j = JSON.parse(t || '{}'); return j && typeof j === 'object' && !Array.isArray(j) ? j : {}; } catch { return {}; } };

export async function probar(clave) {
  try { await cliente(clave).models.list({ limit: 1 }); return ''; }
  catch (e) { return e.status === 429 ? '' : e.status ? `Claude no aceptó la clave (error ${e.status}).` : 'No pude conectarme para comprobar la clave. Revisa tu conexión.'; }
}

function traducir(ms) {
  const s = [];
  for (const m of ms) {
    if (m.role === 'tool') {
      const b = { type: 'tool_result', tool_use_id: id(m.tool_call_id), content: m.content, is_error: m._ok === false };
      if (s.at(-1)?.role === 'user' && Array.isArray(s.at(-1).content)) s.at(-1).content.push(b); else s.push({ role: 'user', content: [b] });
    } else if (m.role === 'user') s.push({ role: 'user', content: m.content });
    else if (m._claude) s.push({ role: 'assistant', content: m._claude });
    else {
      const bs = m.content.trim() ? [{ type: 'text', text: m.content }] : [];
      for (const c of m.tool_calls || []) bs.push({ type: 'tool_use', id: id(c.id), name: c.function.name, input: args(c.function.arguments) });
      if (bs.length) s.push({ role: 'assistant', content: bs });
    }
  }
  return s;
}
const falla = (t) => Object.assign(new Error(t), { flux: t });

export async function responder({ clave, modelo, nombres, mensajes, herramientas, emitir, senal }) {
  const respaldo = !modelo.includes('haiku');
  let r;
  try {
    const flujo = cliente(clave).beta.messages.stream({
      model: modelo, max_tokens: 32000, system: mensajes[0].content, messages: traducir(mensajes.slice(1)),
      tools: herramientas.map(({ function: f }) => ({ name: f.name, description: f.description, input_schema: f.parameters, eager_input_streaming: true })),
      betas: ['thinking-binding-controls-2026-08-01', ...(respaldo ? ['server-side-fallback-2026-07-01'] : [])], ...(respaldo ? { fallbacks: 'default' } : {}),
      cache_control: { type: 'ephemeral' }, output_config: { effort: 'medium' },
      thinking: { type: 'adaptive', block_binding: { prefix_mismatch_behavior: 'drop_block' } },
    }, { signal: senal });
    flujo.on('text', (v) => emitir({ t: 'texto', v }));
    r = await flujo.finalMessage();
  } catch (e) {
    if (e.status === 401 || e.status === 403) throw falla('no aceptó la clave');
    if (e.status === 429) throw falla('llegó a su límite por ahora');
    if (/credit balance/i.test(e.message)) throw falla('dice que tu cuenta no tiene saldo');
    if (e.status) throw falla(e.status >= 500 ? 'está saturado o no responde' : `rechazó la petición (error ${e.status})`);
    throw falla('no se pudo conectar');
  }
  if (!['end_turn', 'tool_use', 'max_tokens', 'stop_sequence'].includes(r.stop_reason)) throw falla(r.stop_reason === 'refusal' ? 'no quiso responder esta petición' : 'no terminó la respuesta');
  const usos = r.content.filter((b) => b.type === 'tool_use'), texto = r.content.filter((b) => b.type === 'text').map((b) => b.text).join('');
  if (usos.length && r.stop_reason !== 'tool_use') throw falla('no alcanzó a terminar la acción');
  if (!usos.length && !texto.trim()) throw falla('devolvió una respuesta vacía');
  const m = { role: 'assistant', content: texto, _modelo: nombres[r.model] || r.model };
  if (!r.content.some((b) => b.type === 'fallback')) m._claude = r.content;
  if (r.stop_reason === 'max_tokens') m._cortado = true;
  if (usos.length) m.tool_calls = usos.map((b) => ({ id: b.id, type: 'function', function: { name: b.name, arguments: JSON.stringify(b.input) } }));
  return m;
}

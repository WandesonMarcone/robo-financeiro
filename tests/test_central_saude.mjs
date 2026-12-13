// Veredito de saúde no topo do Início: ok discreto, atenção com
// motivos, erro de consulta nunca vira "tudo bem".
// Rode com `node --test tests/test_central_saude.mjs`.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
const js = fs.readFileSync(path.join(ROOT, 'admin', 'assets', 'app.js'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'admin', 'assets', 'dashboard.css'), 'utf8');
const sw = fs.readFileSync(path.join(ROOT, 'admin', 'sw.js'), 'utf8');

test('veredito no topo do Início, sem hero nem cartões soltos', () => {
  const inicio = html.indexOf('<section id="inicio" class="view active">');
  const veredito = html.indexOf('id="saude-veredito"');
  const precisa = html.indexOf('id="precisa-de-voce"');
  assert.ok(inicio >= 0 && veredito > inicio && veredito < precisa);
  assert.ok(!html.includes('class="hero"'));
  assert.ok(!html.includes('id="metrics"'));
  assert.ok(!html.includes('SAÚDE DO SISTEMA'));
  assert.ok(js.includes("api('/api/admin/saude')"));
  assert.ok(sw.includes('estrategia-fardada-central-v13'));
  for (const classe of ['.saude-ok', '.saude-atencao', '.saude-problema',
                        '.saude-motivo', '.saude-sinais']) {
    assert.ok(css.includes(classe), `CSS ${classe} ausente`);
  }
});

function montarRender() {
  const inicio = js.indexOf('function renderSaude');
  assert.ok(inicio >= 0, 'renderSaude ausente');
  const trecho = js.slice(inicio, js.indexOf('\nasync function loadSaude', inicio));
  const els = {
    '#saude-veredito': { className: '' },
    '#saude-nivel': { textContent: '', className: '' },
    '#saude-titulo': { textContent: '' },
    '#saude-corpo': { innerHTML: '' },
  };
  const $ = (s) => els[s];
  const esc = (v) => String(v ?? '');
  const formatDate = (v) => (v ? String(v) : '—');
  const formatDateTime = formatDate;
  const renderSaude = new Function('$', 'esc', 'formatDate', 'formatDateTime',
    `${trecho}; return renderSaude;`)($, esc, formatDate, formatDateTime);
  return { renderSaude, els };
}

const sinaisOk = {
  documentos: { erros: 0, pendentes: 0, revisao: 2, ultimo_movimento: '2026-12-11T12:00' },
  execucoes: { ultima: { tipo: 'VARREDURA_FNET', status: 'SUCESSO_TOTAL', quando: '2026-12-11T08:30' }, em_andamento: 0 },
  snapshots: { acoes: { referencia: '2026-12-10' }, fiis: { referencia: '2026-12-10' } },
  servicos: { render: 'ok', neon: 'ok', drive: 'ok', github: 'ok' },
};

test('renderSaude: ok discreto, atenção com motivos', () => {
  const { renderSaude, els } = montarRender();
  renderSaude({ nivel: 'ok', titulo: 'Robô bem', motivos: [],
                sinais: sinaisOk, agenda_nota: 'agenda no cron-job.org' });
  assert.ok(els['#saude-veredito'].className.includes('saude-ok'));
  assert.equal(els['#saude-nivel'].textContent, '✓ Tudo bem');
  assert.ok(!els['#saude-corpo'].innerHTML.includes('saude-motivo'));
  assert.ok(els['#saude-corpo'].innerHTML.includes('VARREDURA_FNET'));

  renderSaude({ nivel: 'atencao', titulo: 'Robô de pé, com ponto de atenção',
                motivos: ['2 documento(s) em erro desde 09/12 14:00'],
                sinais: sinaisOk, agenda_nota: '' });
  assert.ok(els['#saude-veredito'].className.includes('saude-atencao'));
  assert.ok(els['#saude-corpo'].innerHTML.includes('em erro desde 09/12'));
});

test('loadSaude: falha de consulta não vira tudo bem', () => {
  assert.ok(js.includes('Isso não é “tudo bem”'));
  assert.ok(js.includes('loadPendencias();loadSaude();'));
});

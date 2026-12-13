// Cobertura de conjunto em Ativos e cobertura: painel único "o que
// falta" por classe — completo discreto, lacuna com tickers, erro
// visível. Rode com `node --test tests/test_central_cobertura.mjs`.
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

test('painel de cobertura de conjunto em Ativos e cobertura', () => {
  const ativos = html.indexOf('<section id="ativos" class="view">');
  const painel = html.indexOf('COBERTURA DE CONJUNTO');
  assert.ok(ativos >= 0 && painel > ativos);
  assert.ok(html.includes('O que falta, por classe'));
  assert.ok(html.includes('id="coverage-summary"'));
  assert.ok(js.includes("api('/api/admin/cobertura')"));
  assert.ok(sw.includes('estrategia-fardada-central-v13'));
  for (const classe of ['.cobertura-classe', '.cobertura-ok',
                        '.cobertura-lacuna', '.cobertura-tickers',
                        '.cobertura-erro']) {
    assert.ok(css.includes(classe), `CSS ${classe} ausente`);
  }
});

test('renderCobertura: lacuna com tickers, completo discreto, erro visível', () => {
  const inicio = js.indexOf('function renderCobertura');
  assert.ok(inicio >= 0, 'renderCobertura ausente');
  const trecho = js.slice(inicio, js.indexOf('\nfunction ', inicio + 10));
  const box = { innerHTML: '' };
  const badge = { textContent: '', className: '' };
  const $ = (s) => (s === '#coverage-summary' ? box : badge);
  const esc = (v) => String(v ?? '');
  const renderCobertura = new Function('$', 'esc',
    `${trecho}; return renderCobertura;`)($, esc);

  renderCobertura({ classes: [
    { classe: 'ACAO', rotulo: 'Ações', total: 2, dimensoes: [
      { id: 'lpa', rotulo: 'LPA (valuation)', cobertos: 2, total: 2, faltam: [] },
      { id: 'vpa', rotulo: 'VPA (valuation)', cobertos: 1, total: 2, faltam: ['VALE3'] },
      { id: 'logo', rotulo: 'Logo', cobertos: null, total: 2, faltam: [], erro: 'Não foi possível consultar esta dimensão agora.' },
    ] },
    { classe: 'FII', rotulo: 'Fundos imobiliários', total: 35, dimensoes: [
      { id: 'classificacao', rotulo: 'Classificação', cobertos: 34, total: 35, faltam: ['RZTR11'] },
    ] },
  ] });
  assert.ok(box.innerHTML.includes('cobertura-ok'), 'completo discreto ausente');
  assert.ok(box.innerHTML.includes('✓ LPA (valuation) — 2/2 (100%)'));
  assert.ok(box.innerHTML.includes('cobertura-lacuna'));
  assert.ok(box.innerHTML.includes('VPA (valuation)</strong> — 1/2 (50%) · faltam 1'));
  assert.ok(box.innerHTML.includes('<span>VALE3</span>'));
  assert.ok(box.innerHTML.includes('<span>RZTR11</span>'));
  assert.ok(box.innerHTML.includes('cobertura-erro'));
  assert.equal(badge.textContent, '2 lacuna(s)');

  renderCobertura({ classes: [
    { classe: 'FII', rotulo: 'Fundos imobiliários', total: 1, dimensoes: [
      { id: 'logo', rotulo: 'Logo', cobertos: 1, total: 1, faltam: [] },
    ] },
  ] });
  assert.equal(badge.textContent, 'Tudo coberto');
  assert.ok(!box.innerHTML.includes('cobertura-lacuna'));
});

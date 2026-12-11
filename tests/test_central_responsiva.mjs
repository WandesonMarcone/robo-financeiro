// Fase 3 da reorganização da Central (admin/): responsivo.
// Trava o desenho aprovado em 11/12/2026: desktop largo usa a
// largura toda (painel de tipos sem o teto de 600px do formulário
// de conexão), celular com menu gaveta já em 768px, uma coluna e
// alvos de toque >= 44px em telas estreitas, sem rolagem horizontal.
// Rode com `node --test tests/test_central_responsiva.mjs` (Node >= 18).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'admin', 'assets', 'dashboard.css'), 'utf8');
const sw = fs.readFileSync(path.join(ROOT, 'admin', 'sw.js'), 'utf8');

function bloco(marcador) {
  const ini = css.indexOf(marcador);
  assert.ok(ini >= 0, `marcador ausente no CSS: ${marcador}`);
  return css.slice(ini);
}

test('painel de tipos e de limites nao herdam o teto de 600px da conexao', () => {
  assert.ok(html.includes('class="panel doc-rules-panel"'),
    'painel O que coletar deveria ter classe propria');
  assert.ok(html.includes('class="panel market-alerts-panel"'),
    'painel de limites deveria ter classe propria');
  assert.equal((html.match(/connection-panel/g) || []).length, 1,
    'connection-panel deve restar so no formulario de conexao');
  assert.ok(css.includes('.doc-rules-panel,.market-alerts-panel{display:grid;gap:14px;width:100%}'));
});

test('desktop largo usa a largura e ganha colunas', () => {
  const largo = bloco('@media(min-width:1280px)');
  assert.ok(largo.includes('.command-grid{grid-template-columns:repeat(4,minmax(0,1fr))}'));
  assert.ok(largo.includes('.assets-list{grid-template-columns:repeat(6,minmax(0,1fr))}'));
  const xl = bloco('@media(min-width:1600px)');
  assert.ok(xl.includes('.command-grid{grid-template-columns:repeat(5,minmax(0,1fr))}'));
  assert.ok(xl.includes('.assets-list{grid-template-columns:repeat(8,minmax(0,1fr))}'));
  assert.ok(xl.includes('.doc-layer-items{grid-template-columns:repeat(2,minmax(0,1fr))'));
});

test('sem rolagem horizontal: overflow contido e grades minmax(0,...)', () => {
  assert.ok(css.includes('html,body{overflow-x:clip}'));
  assert.ok(css.includes('main{min-width:0}'));
  for (const grade of ['.metrics,.command-grid,.source-grid,.assets-list',
                       '.two-col{grid-template-columns:minmax(0,1.25fr) minmax(0,.75fr)}',
                       '.document-row{grid-template-columns:120px minmax(0,1fr) auto}']) {
    assert.ok(css.includes(grade), `grade sem minmax(0,...): ${grade}`);
  }
});

test('celular: gaveta ja em 768px, uma coluna e toque >= 44px', () => {
  const cel = bloco('@media(max-width:768px)');
  assert.ok(cel.includes('.sidebar{transform:translateX(-100%)'),
    'menu deveria virar gaveta em 768px');
  assert.ok(cel.includes('.mobile-menu{display:block'),
    'hamburguer deveria aparecer em 768px');
  assert.ok(cel.includes('min-height:44px'), 'alvos de toque >= 44px');
  assert.ok(cel.includes('.doc-rules-grid{grid-template-columns:minmax(0,1fr)}'),
    'tipos em uma coluna no celular');
  const estreito = bloco('@media(max-width:560px)');
  assert.ok(estreito.includes('.metrics,.command-grid,.source-grid,.assets-list{grid-template-columns:minmax(0,1fr)}'),
    'grades em uma coluna no celular estreito');
  assert.ok(estreito.includes('.document-row{grid-template-columns:minmax(0,1fr)'));
  assert.ok(estreito.includes('.data-field b{white-space:normal'),
    'valores longos nao podem estourar a tela');
});

test('tablet intermediario coerente', () => {
  const tab = bloco('@media(max-width:900px){\n  main{padding:20px 22px 48px}');
  assert.ok(tab.includes('.two-col{grid-template-columns:minmax(0,1fr)}'));
  assert.ok(tab.includes('.source-grid{grid-template-columns:repeat(2,minmax(0,1fr))}'));
});

test('nenhum painel sumiu e cache do PWA subiu', () => {
  for (const id of ['document-rules-config', 'save-document-rules',
                    'market-alerts-config', 'api-token', 'fold-config-comandos',
                    'assets-list', 'saude-veredito']) {
    assert.ok(html.includes(`id="${id}"`), `painel ${id} sumiu`);
  }
  assert.ok(sw.includes('estrategia-fardada-central-v13'), 'cache nao foi bumpado');
});

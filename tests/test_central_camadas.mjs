// Teste das camadas minimizadas de "O que coletar" (11/12/2026):
// cada camada (Essencial/Recomendado/Opcional/Ruído) abre fechada,
// com contador no cabeçalho e caixa de seleção que marca/desmarca a
// camada inteira (parcial = indeterminate). "Selecionar recomendados"
// e "Limpar" refletem nas caixinhas; a busca abre a camada com
// resultado; nada salva sozinho e o contrato de salvamento
// (GET/POST /api/admin/settings/document-rules) não muda.
//
// Rode com `node --test tests/test_central_camadas.mjs`.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const APP_JS = path.join(ROOT, 'admin', 'assets', 'app.js');
const APP_CSS = path.join(ROOT, 'admin', 'assets', 'app.css');
const DASH_CSS = path.join(ROOT, 'admin', 'assets', 'dashboard.css');
const SW_JS = path.join(ROOT, 'admin', 'sw.js');

const AVAILABLE = {
  FII: ['Relatorio Gerencial', 'Fato Relevante', 'Informe Mensal', 'Aviso aos Cotistas', 'Demonstracoes Financeiras', 'Rendimentos', 'Apresentação Trimestral De Resultados', 'Informe Trimestral', 'Edital de Convocacao', 'Boletim de Voto a Distancia', 'Comunicado ao Mercado', 'Ata de Assembleia', 'Assembleia Geral', 'Nova Emissao de Cotas', 'Oferta Publica', 'Proposta Emissão de Cotas', 'Laudo de Avaliacao', 'Relatorio Anual', 'Relatorio do Administrador', 'Regulamento', 'Prospecto', 'Alteracao de Regulamento', 'Relatório do Representante de Cotistas', 'Carta Consulta', 'Sumário das Decisões', 'Proposta do Administrador', 'Rentabilidade'],
  ACAO: ['Fato Relevante', 'Aviso aos Acionistas', 'Comunicado ao Mercado', 'Demonstracoes Financeiras', 'Apresentação de Resultados', 'Edital de Convocacao', 'Boletim de Voto a Distancia'],
};

function makeClassList() {
  const set = new Set();
  return {
    add: (...n) => n.forEach((x) => set.add(x)),
    remove: (...n) => n.forEach((x) => set.delete(x)),
    toggle: (n, f) => { const v = f !== undefined ? f : !set.has(n); if (v) set.add(n); else set.delete(n); return v; },
    contains: (n) => set.has(n),
  };
}
function makeElement(tag = 'div') {
  return {
    tagName: String(tag).toUpperCase(), children: [], dataset: {}, style: {},
    classList: makeClassList(), value: '', textContent: '', innerHTML: '',
    checked: false, disabled: false, required: false,
    append(...k) { this.children.push(...k); },
    appendChild(k) { this.children.push(k); return k; },
    setAttribute() {}, getAttribute() { return null; },
    addEventListener() {}, removeEventListener() {},
    closest() { return null; },
    querySelector() { return makeElement(); },
    querySelectorAll() { return []; },
    insertAdjacentElement() {}, showModal() {}, close() {}, click() {}, focus() {},
  };
}
function loadApp() {
  const sandbox = {
    console, setTimeout, clearTimeout,
    document: {
      body: makeElement('body'), head: makeElement('head'),
      createElement: (t) => makeElement(t),
      querySelector: () => makeElement(),
      querySelectorAll: () => [],
      addEventListener() {}, removeEventListener() {},
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    fetch: async () => { throw new Error('fetch nao deve ser chamado'); },
    alert() {}, confirm: () => false, prompt: () => null,
  };
  sandbox.window = sandbox;
  sandbox.scrollTo = () => {};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_JS, 'utf8'), sandbox, { filename: 'app.js' });
  return sandbox;
}
function render(app, rules) {
  return app.renderDocumentRulesHtml({
    available: AVAILABLE, rules, min_days: 1, max_days: 365,
  });
}

test('camadas vem minimizadas, com contador e caixa de selecao', () => {
  const app = loadApp();
  const html = render(app, {
    FII: { days: 30, types: ['Relatorio Gerencial'] },
    ACAO: { days: 30, types: [...AVAILABLE.ACAO] },
  });
  // FII tem 4 camadas, Ações tem 3 (sem Opcional): 7 blocos.
  const blocos = [...html.matchAll(/<details class="doc-layer"[^>]*>/g)];
  assert.equal(blocos.length, 7);
  for (const bloco of blocos) {
    assert.ok(!/\bopen\b/.test(bloco[0]), `camada abre expandida: ${bloco[0]}`);
  }
  // Caixa de seleção por camada, identificada por classe + camada.
  for (const sel of [
    'data-doc-layer-toggle="FII" data-doc-layer-id="essencial"',
    'data-doc-layer-toggle="FII" data-doc-layer-id="recomendado"',
    'data-doc-layer-toggle="FII" data-doc-layer-id="opcional"',
    'data-doc-layer-toggle="FII" data-doc-layer-id="ruido"',
    'data-doc-layer-toggle="ACAO" data-doc-layer-id="essencial"',
    'data-doc-layer-toggle="ACAO" data-doc-layer-id="recomendado"',
    'data-doc-layer-toggle="ACAO" data-doc-layer-id="ruido"',
  ]) assert.ok(html.includes(sel), `caixa da camada ausente: ${sel}`);
  // Contador no cabeçalho reflete o salvo, sem abrir o bloco.
  assert.ok(html.includes('data-doc-layer-counter="FII:essencial">1 de 5 marcados'));
  assert.ok(html.includes('data-doc-layer-counter="FII:recomendado">0 de 7 marcados'));
  assert.ok(html.includes('data-doc-layer-counter="FII:ruido">0 de 8 marcados'));
  assert.ok(html.includes('data-doc-layer-counter="ACAO:essencial">4 de 4 marcados'));
  // Camada toda marcada abre com a caixinha marcada; parcial/none, não.
  assert.ok(/data-doc-layer-toggle="ACAO" data-doc-layer-id="essencial"[^>]*checked/.test(html));
  assert.ok(!/data-doc-layer-toggle="FII" data-doc-layer-id="essencial"[^>]*checked/.test(html));
  // Tipos continuam no contrato de salvamento, agora com a camada.
  assert.equal((html.match(/data-rule-type="FII" data-rule-layer=/g) || []).length, 27);
  assert.equal((html.match(/data-rule-type="ACAO" data-rule-layer=/g) || []).length, 7);
});

test('caixa da camada marca/limpa tudo e parcial e indeterminate', () => {
  const app = loadApp();
  const boxes = [{ checked: true }, { checked: false }, { checked: false }];
  assert.deepEqual({ ...app.docLayerState(boxes) },
    { total: 3, marcados: 1, todos: false, nenhum: false, parcial: true });
  let estado = app.applyDocLayerSelection(boxes, true);
  assert.ok(boxes.every((b) => b.checked));
  assert.deepEqual({ ...estado },
    { total: 3, marcados: 3, todos: true, nenhum: false, parcial: false });
  estado = app.applyDocLayerSelection(boxes, false);
  assert.ok(boxes.every((b) => !b.checked));
  assert.deepEqual({ ...estado },
    { total: 3, marcados: 0, todos: false, nenhum: true, parcial: false });
  // A sincronização do cabeçalho usa checked + indeterminate.
  const js = fs.readFileSync(APP_JS, 'utf8');
  assert.ok(js.includes('toggle.checked=estado.todos'));
  assert.ok(js.includes('toggle.indeterminate=estado.parcial'));
  // Clicar na caixinha não abre/fecha o bloco minimizado.
  assert.ok(js.includes("toggle.closest('.doc-layer-select')?.addEventListener('click',event=>event.stopPropagation())"));
});

test('recomendados e limpar refletem nas caixinhas das camadas', () => {
  const js = fs.readFileSync(APP_JS, 'utf8');
  // Os dois botões mexem nos tipos e chamam a mesma sincronização
  // que atualiza contador total, contadores de camada e caixinhas.
  const trecho = js.slice(js.indexOf("box.querySelectorAll('[data-doc-action]')"),
    js.indexOf("box.querySelectorAll('[data-doc-layer-toggle]')"));
  assert.ok(trecho.includes("botao.dataset.docAction==='recommended'"));
  assert.ok(trecho.includes('updateDocRuleCounters()'));
  const sync = js.slice(js.indexOf('function updateDocRuleCounters()'),
    js.indexOf('function bindDocumentRules'));
  assert.ok(sync.includes("$$('[data-doc-layer-toggle]')"));
  assert.ok(sync.includes('data-doc-layer-counter'));
});

test('busca revela resultado e limpar a busca minimiza de novo', () => {
  const js = fs.readFileSync(APP_JS, 'utf8');
  assert.ok(js.includes('grupo.open=Boolean(termo)&&visiveis'),
    'busca nao abre a camada com resultado');
  assert.ok(js.includes("grupo.classList.toggle('hidden',!visiveis)"),
    'busca nao esconde camada sem resultado');
});

test('nada salva sozinho e o endpoint de salvamento nao muda', () => {
  const js = fs.readFileSync(APP_JS, 'utf8');
  assert.ok(js.includes("api('/api/admin/settings/document-rules',{method:'POST'"));
  assert.ok(js.includes("$$('[data-rule-type]:checked')"));
  // O handler da caixinha só marca tipos e atualiza contadores.
  const trecho = js.slice(js.indexOf("box.querySelectorAll('[data-doc-layer-toggle]')"),
    js.indexOf("box.querySelectorAll('[data-doc-search]')"));
  assert.ok(!trecho.includes('api('), 'caixa da camada nao pode salvar sozinha');
  assert.ok(!trecho.includes('saveDocumentRules'));
});

test('toque de 44px e cache do PWA atualizado', () => {
  const css = fs.readFileSync(APP_CSS, 'utf8');
  assert.ok(css.includes('.doc-layer-select{display:flex;align-items:center;justify-content:center;min-width:44px;min-height:44px'));
  assert.ok(css.includes('.doc-layer-summary{display:flex;align-items:center;gap:10px;min-height:48px'));
  const dash = fs.readFileSync(DASH_CSS, 'utf8');
  assert.ok(dash.includes('.doc-layer-items{grid-template-columns:repeat(2,minmax(0,1fr))'),
    'desktop largo perdeu as duas colunas de tipos');
  assert.ok(fs.readFileSync(SW_JS, 'utf8').includes('estrategia-fardada-central-v11'));
});

// Teste de regressao da Central de Controle (admin/): as 6 secoes da
// fase 1 da reorganizacao (Inicio, Documentos, Ativos e cobertura,
// Alertas, Historico, Configuracoes) devem carregar os dados ao abrir,
// sem depender do botao "Atualizar".
//
// Causa raiz (auditoria 08/12/2026, area 2, ALTO): openView() em
// admin/assets/app.js nao carregava essas duas abas, e o ouvinte de
// clique em fase de captura (document, capture=true) usa
// stopImmediatePropagation() nos cliques de .nav — o que anula os
// gatilhos em fase de bolha, inclusive o onclick de .nav em app.js
// (que CHAMA loadStockOpportunities) e o listener que users.js
// coloca no botao "Usuarios". O unico caminho vivo para o clique na
// navegacao e openView(), via o ouvinte de captura.
//
// O teste carrega os dois scripts reais num contexto vm com um DOM
// falso minimo, substitui os carregadores por espiões e verifica:
//  1. openView('alertas') chama alertas, limites e oportunidades;
//  2. openView('configuracoes') chama usuarios, mercado e fontes;
//  3. um clique real na navegacao (.nav) chega a openView() pelo
//     ouvinte de captura e dispara o carregamento da aba;
//  4. controle: openView('documentos') continua chamando
//     loadDocuments() (prova que o harness enxerga os carregadores).
//
// Sem harness JS no repo: rode com `node tests/test_central_abas.mjs`
// (Node >= 18). O CI executa este arquivo no job `testes`.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const APP_JS = path.join(ROOT, 'admin', 'assets', 'app.js');
const USERS_JS = path.join(ROOT, 'admin', 'assets', 'users.js');

function makeClassList() {
  const set = new Set();
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    toggle: (name, force) => {
      const value = force !== undefined ? force : !set.has(name);
      if (value) set.add(name); else set.delete(name);
      return value;
    },
    contains: (name) => set.has(name),
  };
}

function makeElement(tag = 'div') {
  return {
    tagName: String(tag).toUpperCase(),
    children: [],
    dataset: {},
    style: {},
    classList: makeClassList(),
    value: '',
    textContent: '',
    innerHTML: '',
    checked: false,
    disabled: false,
    required: false,
    append(...kids) { this.children.push(...kids); },
    appendChild(kid) { this.children.push(kid); return kid; },
    setAttribute() {},
    getAttribute() { return null; },
    addEventListener() {},
    removeEventListener() {},
    closest() { return null; },
    querySelector() { return makeElement(); },
    querySelectorAll() { return []; },
    insertAdjacentElement() {},
    showModal() {},
    close() {},
    click() {},
    focus() {},
  };
}

// Carrega app.js + users.js num contexto vm e devolve o sandbox com
// espiões no lugar dos carregadores. `calls` registra cada chamada.
function loadCentral() {
  const documentListeners = [];
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    document: {
      body: makeElement('body'),
      head: makeElement('head'),
      createElement: (tag) => makeElement(tag),
      querySelector: () => makeElement(),
      querySelectorAll: () => [],
      addEventListener: (type, handler, options) => {
        documentListeners.push({ type, handler, capture: options === true });
      },
      removeEventListener: () => {},
    },
    localStorage: {
      getItem: () => null, setItem: () => {}, removeItem: () => {},
    },
    sessionStorage: {
      getItem: () => null, setItem: () => {}, removeItem: () => {},
    },
    fetch: async () => { throw new Error('fetch nao deve ser chamado no teste'); },
    alert: () => {},
    confirm: () => false,
    prompt: () => null,
  };
  sandbox.window = sandbox;
  sandbox.scrollTo = () => {};
  sandbox.documentListeners = documentListeners;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP_JS, 'utf8'), sandbox, { filename: 'app.js' });
  vm.runInContext(fs.readFileSync(USERS_JS, 'utf8'), sandbox, { filename: 'users.js' });

  const calls = [];
  const spy = (name) => (...args) => { calls.push(name); return undefined; };
  for (const name of ['refresh', 'loadStockOpportunities', 'loadUsersPanel', 'loadDocuments',
    'loadAssets', 'loadCoverage', 'loadHistory', 'loadAlerts', 'loadMarket',
    'loadSources', 'loadStorage', 'loadMarketAlerts', 'loadDocumentRules']) {
    sandbox[name] = spy(name);
  }
  return { sandbox, calls, documentListeners };
}

function clickNav(documentListeners, viewName) {
  const nav = { dataset: { view: viewName } };
  const event = {
    target: { closest: (sel) => (sel === '.nav' ? nav : null) },
    preventDefault: () => {},
    stopImmediatePropagation: () => {},
  };
  // Emula a fase de captura: os ouvintes de captura do document rodam
  // antes de qualquer handler no alvo — e o stopImmediatePropagation
  // deles impede os handlers de bolha (o onclick de .nav e o listener
  // de users.js). So o ouvinte de captura pode rotear o clique.
  for (const { type, handler, capture } of documentListeners) {
    if (type === 'click' && capture) handler(event);
  }
  return event;
}

test('openView("inicio") recarrega o panorama', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('inicio');
  assert.ok(calls.includes('refresh'), `chamadas: ${calls.join(', ')}`);
});

test('openView("documentos") carrega documentos e regras (O que coletar)', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('documentos');
  assert.ok(calls.includes('loadDocuments'), `chamadas: ${calls.join(', ')}`);
  assert.ok(calls.includes('loadDocumentRules'), `chamadas: ${calls.join(', ')}`);
});

test('openView("ativos") carrega ativos e cobertura', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('ativos');
  assert.ok(calls.includes('loadAssets'), `chamadas: ${calls.join(', ')}`);
  assert.ok(calls.includes('loadCoverage'), `chamadas: ${calls.join(', ')}`);
});

test('openView("alertas") carrega eventos, limites e oportunidades', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('alertas');
  for (const name of ['loadAlerts', 'loadMarketAlerts', 'loadStockOpportunities']) {
    assert.ok(calls.includes(name), `esperava ${name}, chamadas: ${calls.join(', ')}`);
  }
});

test('openView("historico") carrega historico', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('historico');
  assert.ok(calls.includes('loadHistory'), `chamadas: ${calls.join(', ')}`);
});

test('openView("configuracoes") carrega usuarios, mercado e fontes', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('configuracoes');
  for (const name of ['loadUsersPanel', 'loadMarket', 'loadSources']) {
    assert.ok(calls.includes(name), `esperava ${name}, chamadas: ${calls.join(', ')}`);
  }
});

test('clique na navegacao "Alertas" carrega via ouvinte de captura', () => {
  const { calls, documentListeners } = loadCentral();
  clickNav(documentListeners, 'alertas');
  assert.ok(calls.includes('loadStockOpportunities'),
    `esperava loadStockOpportunities apos o clique, chamadas: ${calls.join(', ')}`);
});

test('clique na navegacao "Documentos" carrega regras via captura', () => {
  const { calls, documentListeners } = loadCentral();
  clickNav(documentListeners, 'documentos');
  assert.ok(calls.includes('loadDocumentRules'),
    `esperava loadDocumentRules apos o clique, chamadas: ${calls.join(', ')}`);
});

// Item 40 (auditoria 08/12): tres telas de configuracao eram apagadas
// pelo JavaScript na inicializacao. A PR #168 restaurou "Tipos e janela
// por classe" e removeu os paineis globais duplicados ("Janela de
// documentos" e "Filtro de coleta"). Estes testes travam o estado:
// painel por classe presente em Documentos (fase 1),
// nenhum codigo removendo paineis e nenhum HTML morto dos globais.
test('menu tem exatamente as 6 secoes da fase 1, na ordem', () => {
  const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
  const nav = [...html.matchAll(/class="nav[^"]*" data-view="([^"]+)">[^<]*<span>([^<]+)<\/span>/g)]
    .map((m) => [m[1], m[2]]);
  assert.deepEqual(nav, [
    ['inicio', 'Início'],
    ['documentos', 'Documentos'],
    ['ativos', 'Ativos e cobertura'],
    ['alertas', 'Alertas'],
    ['historico', 'Histórico'],
    ['configuracoes', 'Configurações'],
  ]);
});

function secao(html, id, proxima) {
  const ini = html.indexOf(`<section id="${id}" class="view`);
  assert.ok(ini >= 0, `secao ${id} ausente`);
  const fim = proxima ? html.indexOf(`<section id="${proxima}" class="view`, ini) : html.length;
  return html.slice(ini, fim);
}

test('paineis estao nas secoes certas (mapa da auditoria)', () => {
  const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
  const documentos = secao(html, 'documentos', 'ativos');
  assert.ok(documentos.includes('id="document-rules-config"'),
    'O que coletar nao esta em Documentos');
  assert.ok(documentos.includes('id="save-document-rules"'));
  const ativos = secao(html, 'ativos', 'alertas');
  assert.ok(ativos.includes('id="coverage-summary"'),
    'cobertura nao esta em Ativos e cobertura');
  const alertas = secao(html, 'alertas', 'historico');
  assert.ok(alertas.includes('id="market-alerts-config"'),
    'limites nao estao em Alertas');
  assert.ok(alertas.includes('id="stock-opportunities-list"'),
    'oportunidades nao estao em Alertas');
  const configuracoes = secao(html, 'configuracoes', null);
  for (const id of ['api-token', 'users-list', 'fold-config-comandos', 'market-summary',
                    'sources-grid', 'storage-grid']) {
    assert.ok(configuracoes.includes(`id="${id}"`), `${id} nao esta em Configuracoes`);
  }
  assert.ok(!configuracoes.includes('id="document-rules-config"'),
    'regras de documentos voltaram para Configuracoes');
  assert.ok(!configuracoes.includes('id="notifications-list"'),
    'notificacoes duplicadas voltaram para Usuarios');
  const historico = secao(html, 'historico', 'configuracoes');
  assert.ok(historico.includes('id="history-notifications"'),
    'notificacoes nao estao no Historico');
});

test('codigo morto da auditoria foi removido', () => {
  const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
  const js = fs.readFileSync(APP_JS, 'utf8');
  for (const morto of ['refresh-instruments', 'register-instrument', 'open-command']) {
    assert.ok(!html.includes(morto), `${morto} voltou ao HTML`);
    assert.ok(!js.includes(morto), `${morto} voltou ao JS`);
  }
  assert.ok(!js.includes('internacionais'), 'view fantasma internacionais voltou');
  assert.equal((js.match(/^function renderAssets\(/gm) || []).length, 1);
  assert.equal((js.match(/^function showProgress\(/gm) || []).length, 1);
});

test('painel de regras por classe existe e paineis globais nao voltaram', () => {
  const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
  assert.ok(html.includes('id="document-rules-config"'),
    'painel Tipos e janela por classe ausente do HTML');
  assert.ok(html.includes('id="save-document-rules"'),
    'botao Salvar regras por classe ausente do HTML');
  assert.ok(!html.includes('id="document-window-days"'),
    'HTML morto da Janela de documentos global voltou');
  assert.ok(!html.includes('id="document-types-config"'),
    'HTML morto do Filtro de coleta global voltou');
});

test('app.js nao remove paineis de configuracao na inicializacao', () => {
  const js = fs.readFileSync(APP_JS, 'utf8');
  assert.ok(!js.includes("closest('section.panel')?.remove()"),
    'codigo que apagava as telas de configuracao voltou');
  assert.ok(js.includes("/api/admin/settings/document-rules"),
    'painel nao consulta/salva mais pelas regras por classe');
});

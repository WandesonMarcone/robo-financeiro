// Teste de regressao da Central de Controle (admin/): as abas
// "Oportunidades" e "Usuarios e favoritos" devem carregar os dados ao
// abrir, sem depender do botao "Atualizar".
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
//  1. openView('oportunidades') chama loadStockOpportunities();
//  2. openView('usuarios') chama loadUsersPanel();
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
  for (const name of ['loadStockOpportunities', 'loadUsersPanel', 'loadDocuments',
    'loadAssets', 'loadHistory', 'loadAlerts', 'loadMarket', 'loadInstruments',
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

test('openView("oportunidades") carrega as oportunidades', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('oportunidades');
  assert.ok(calls.includes('loadStockOpportunities'),
    `esperava loadStockOpportunities, chamadas: ${calls.join(', ')}`);
});

test('openView("usuarios") carrega o painel de usuarios', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('usuarios');
  assert.ok(calls.includes('loadUsersPanel'),
    `esperava loadUsersPanel, chamadas: ${calls.join(', ')}`);
});

test('clique na navegacao "Oportunidades" carrega via ouvinte de captura', () => {
  const { calls, documentListeners } = loadCentral();
  clickNav(documentListeners, 'oportunidades');
  assert.ok(calls.includes('loadStockOpportunities'),
    `esperava loadStockOpportunities apos o clique, chamadas: ${calls.join(', ')}`);
});

test('clique na navegacao "Usuarios e favoritos" carrega via ouvinte de captura', () => {
  const { calls, documentListeners } = loadCentral();
  clickNav(documentListeners, 'usuarios');
  assert.ok(calls.includes('loadUsersPanel'),
    `esperava loadUsersPanel apos o clique, chamadas: ${calls.join(', ')}`);
});

test('controle: openView("documentos") continua carregando documentos', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('documentos');
  assert.ok(calls.includes('loadDocuments'),
    `esperava loadDocuments, chamadas: ${calls.join(', ')}`);
});

// Item 40 (auditoria 08/12): tres telas de configuracao eram apagadas
// pelo JavaScript na inicializacao. A PR #168 restaurou "Tipos e janela
// por classe" e removeu os paineis globais duplicados ("Janela de
// documentos" e "Filtro de coleta"). Estes testes travam o estado:
// painel por classe presente e carregando ao abrir "Conexao e regras",
// nenhum codigo removendo paineis e nenhum HTML morto dos globais.
test('openView("config") carrega alertas e regras documentais por classe', () => {
  const { sandbox, calls } = loadCentral();
  sandbox.openView('config');
  assert.ok(calls.includes('loadMarketAlerts'),
    `esperava loadMarketAlerts, chamadas: ${calls.join(', ')}`);
  assert.ok(calls.includes('loadDocumentRules'),
    `esperava loadDocumentRules, chamadas: ${calls.join(', ')}`);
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

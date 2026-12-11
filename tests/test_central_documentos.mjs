// Teste da tela "Tipos e janela por classe" agrupada por camada de
// utilidade (11/12/2026): nem todo tipo de documento de FII importa,
// entao a Central agrupa Essencial/Recomendado/Opcional/Ruido com
// descricao curta, contador, busca e botoes "Selecionar recomendados"
// e "Limpar" — sem mudar o contrato de salvamento (dias + tipos por
// classe via data-doc-days/data-rule-type) e sem forcar selecao nova:
// a tela abre mostrando o que esta salvo no Neon.
//
// Rode com `node --test tests/test_central_documentos.mjs`.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const APP_JS = path.join(ROOT, 'admin', 'assets', 'app.js');

// Espelho de TIPOS_DOCUMENTOS_PADRAO (services/configuracoes_sistema.py).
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

test('todo tipo da tela tem camada e descricao proprias', () => {
  const app = loadApp();
  for (const [classe, tipos] of Object.entries(AVAILABLE)) {
    for (const tipo of tipos) {
      const meta = app.docTypeMeta(tipo, classe);
      assert.ok(['essencial', 'recomendado', 'opcional', 'ruido'].includes(meta.layer),
        `${classe}/${tipo} sem camada valida`);
      assert.ok(meta.desc && !meta.desc.startsWith('Documento guardado no arquivo'),
        `${classe}/${tipo} caiu na descricao generica`);
    }
  }
});

test('recomendados de FII sao Essencial + Recomendado (12 de 27)', () => {
  const app = loadApp();
  const rec = app.recommendedDocTypes(AVAILABLE.FII, 'FII');
  assert.deepEqual([...rec].sort(), [
    'Alteracao de Regulamento', 'Aviso aos Cotistas', 'Comunicado ao Mercado',
    'Demonstracoes Financeiras', 'Fato Relevante', 'Informe Mensal',
    'Informe Trimestral', 'Laudo de Avaliacao', 'Nova Emissao de Cotas',
    'Regulamento', 'Relatorio Gerencial', 'Rendimentos',
  ].sort());
  for (const ruido of ['Edital de Convocacao', 'Boletim de Voto a Distancia',
    'Ata de Assembleia', 'Assembleia Geral', 'Oferta Publica',
    'Proposta Emissão de Cotas', 'Sumário das Decisões']) {
    assert.ok(!rec.includes(ruido), `${ruido} nao pode ser recomendado`);
  }
});

test('recomendados de acoes excluem edital e boletim de voto', () => {
  const app = loadApp();
  assert.deepEqual(app.recommendedDocTypes(AVAILABLE.ACAO, 'ACAO'), [
    'Fato Relevante', 'Aviso aos Acionistas', 'Comunicado ao Mercado',
    'Demonstracoes Financeiras', 'Apresentação de Resultados',
  ]);
});

test('tela agrupa por camada e abre mostrando o que esta salvo', () => {
  const app = loadApp();
  const html = app.renderDocumentRulesHtml({
    available: AVAILABLE,
    rules: {
      FII: { days: 30, types: ['Relatorio Gerencial'] },
      ACAO: { days: 45, types: [...AVAILABLE.ACAO] },
    },
    min_days: 1, max_days: 365,
  });
  for (const titulo of ['Essencial', 'Recomendado', 'Opcional / arquivo', 'Ruído']) {
    assert.ok(html.includes(titulo), `grupo ${titulo} ausente`);
  }
  // Contrato de salvamento intacto: dias e tipos por classe.
  assert.ok(html.includes('data-doc-days="FII"'));
  assert.ok(html.includes('data-doc-days="ACAO"'));
  assert.ok(html.includes('value="45"'), 'dias salvos de acoes nao refletidos');
  assert.equal((html.match(/data-rule-type="FII"/g) || []).length, 27);
  assert.equal((html.match(/data-rule-type="ACAO"/g) || []).length, 7);
  // So o tipo salvo de FII vem marcado; recomendados nao sao forcados.
  const fiiMarcados = [...html.matchAll(/data-rule-type="FII"[^>]* value="([^"]+)" checked/g)]
    .map((m) => m[1]);
  assert.deepEqual(fiiMarcados, ['Relatorio Gerencial']);
  const acaoMarcados = [...html.matchAll(/data-rule-type="ACAO"[^>]* value="([^"]+)" checked/g)]
    .map((m) => m[1]);
  assert.equal(acaoMarcados.length, 7);
  // Contador, busca e botoes por classe.
  for (const classe of ['FII', 'ACAO']) {
    assert.ok(html.includes(`data-doc-counter="${classe}"`));
    assert.ok(html.includes(`data-doc-search="${classe}"`));
    assert.ok(html.includes(`data-doc-action="recommended" data-doc-class="${classe}"`));
    assert.ok(html.includes(`data-doc-action="clear" data-doc-class="${classe}"`));
  }
  assert.ok(html.includes('Selecionar recomendados'));
  // Descricao curta visivel junto do tipo.
  assert.ok(html.includes('Fonte da extração de IA'));
});

test('salvar continua postando regras por classe no mesmo endpoint', () => {
  const js = fs.readFileSync(APP_JS, 'utf8');
  assert.ok(js.includes("api('/api/admin/settings/document-rules',{method:'POST'"),
    'saveDocumentRules mudou de endpoint/metodo');
  assert.ok(js.includes("$$('[data-rule-type]:checked')"),
    'saveDocumentRules nao le mais os checkboxes por classe');
  assert.ok(js.includes("$$('[data-doc-days]')"),
    'saveDocumentRules nao le mais os dias por classe');
});

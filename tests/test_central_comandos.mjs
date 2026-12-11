// Fase 4 da reorganização da Central (admin/): grade de comandos
// dissolvida. Cada comando mora na seção do assunto dele, uma vez só,
// em bloco recolhível; Configurações fica com os técnicos. Backfill de
// gerenciais exposto em Documentos reusando a ação existente
// buscar_gerencial_historico_fii (backend não muda nesta fase).
// Rode com `node --test tests/test_central_comandos.mjs` (Node >= 18).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const html = fs.readFileSync(path.join(ROOT, 'admin', 'index.html'), 'utf8');
const js = fs.readFileSync(path.join(ROOT, 'admin', 'assets', 'app.js'), 'utf8');
const sw = fs.readFileSync(path.join(ROOT, 'admin', 'sw.js'), 'utf8');
const api = fs.readFileSync(path.join(ROOT, 'services', 'admin_api.py'), 'utf8');

function secao(id, proxima) {
  const ini = html.indexOf(`<section id="${id}" class="view`);
  assert.ok(ini >= 0, `secao ${id} ausente`);
  const fim = proxima ? html.indexOf(`<section id="${proxima}" class="view`, ini) : html.length;
  return html.slice(ini, fim);
}

const ESPERADO = {
  documentos: ['buscar_documentos_workflow', 'buscar_gerencial_historico_fii',
               'processar_acoes_ia', 'processar_pendentes_acao',
               'processar_pendentes_fii'],
  alertas: ['buscar_oportunidades'],
  ativos: ['atualizar_ativo', 'coletar_fundamentos_valuation'],
  configuracoes: ['corrigir_taxonomia_fiis', 'gerar_resumos_ia',
                  'alimentar_ia', 'auditar_drive', 'diagnostico_fontes'],
};

function comandosDeclarados() {
  const bloco = js.slice(js.indexOf('const commands=['), js.indexOf('];', js.indexOf('const commands=[')));
  const mapa = {};
  for (const m of bloco.matchAll(/\{id:'([^']+)',secao:'([^']+)'/g)) {
    assert.ok(!(m[1] in mapa), `comando duplicado na lista: ${m[1]}`);
    mapa[m[1]] = m[2];
  }
  return mapa;
}

test('cada comando na secao certa, uma vez so', () => {
  const mapa = comandosDeclarados();
  for (const [secaoId, ids] of Object.entries(ESPERADO)) {
    for (const id of ids) assert.equal(mapa[id], secaoId, `${id} deveria estar em ${secaoId}`);
  }
  assert.equal(Object.keys(mapa).length,
    Object.values(ESPERADO).flat().length, 'comando fora do mapa esperado');
});

test('grade antiga sumiu e cada secao tem sua grade recolhivel', () => {
  assert.ok(!html.includes('id="command-grid"'), 'grade unica antiga ainda existe');
  const ordem = ['inicio', 'documentos', 'ativos', 'alertas', 'historico', 'configuracoes'];
  const folds = { documentos: 'fold-doc-comandos', ativos: 'fold-ativos-comandos',
                  alertas: 'fold-alertas-comandos', configuracoes: 'fold-config-comandos' };
  for (const [secaoId, foldId] of Object.entries(folds)) {
    const trecho = secao(secaoId, ordem[ordem.indexOf(secaoId) + 1] || null);
    assert.ok(trecho.includes(`id="${foldId}"`), `${foldId} fora de ${secaoId}`);
    assert.ok(trecho.includes(`data-command-grid="${secaoId}"`),
      `grade de ${secaoId} ausente`);
    const fold = trecho.slice(trecho.indexOf(`id="${foldId}"`));
    assert.ok(!fold.slice(0, 200).includes(' open'), `${foldId} deveria nascer fechado`);
  }
  assert.ok(js.includes("$$('[data-command-grid]')"), 'render por secao ausente');
  assert.ok(js.includes('c.secao===grid.dataset.commandGrid'));
});

test('botoes duplicados fora da grade foram removidos', () => {
  assert.ok(!html.includes('data-command="buscar_oportunidades"'),
    'varredura duplicada no cabecalho de Oportunidades');
  assert.ok(!html.includes('forcar_documentos'),
    'buscar documentos duplicado no cabecalho de Documentos');
});

test('backfill de gerenciais em Documentos reusa a acao existente', () => {
  assert.ok(js.includes("title:'Backfill de gerenciais de FIIs'"));
  assert.ok(js.includes('Dias para trás (1 a 30)'), 'periodo do backfill sem rotulo claro');
  // Backend nao muda: a acao ja existia com trava de 1 a 30 dias.
  assert.ok(api.includes('action == "buscar_gerencial_historico_fii"'));
  assert.ok(api.includes('permitir_backfill=True'));
});

test('dialogo e endpoint dos comandos intactos', () => {
  assert.ok(js.includes("api('/api/admin/commands'"), 'endpoint de comandos mudou');
  assert.ok(js.includes('function dialog(action)'));
  assert.ok(html.includes('id="command-dialog"'));
  assert.ok(html.includes('dialog-warning'), 'aviso do Buscar documentos sumiu');
});

test('cache do PWA bumpado', () => {
  assert.ok(sw.includes('estrategia-fardada-central-v11'), 'cache nao foi bumpado');
});

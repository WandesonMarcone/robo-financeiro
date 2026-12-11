// Fase 2 da reorganização da Central (admin/): seções compactas.
// Trava o desenho aprovado em 11/12/2026: "O que coletar" no topo de
// Documentos, blocos secundários recolhíveis fechados por padrão em
// todas as seções, card inútil e botão duplicado removidos, aviso no
// diálogo "Buscar documentos" e salvamentos nos mesmos endpoints.
// Rode com `node --test tests/test_central_compacta.mjs` (Node >= 18).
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

function secao(id, proxima) {
  const ini = html.indexOf(`<section id="${id}" class="view`);
  assert.ok(ini >= 0, `secao ${id} ausente`);
  const fim = proxima ? html.indexOf(`<section id="${proxima}" class="view`, ini) : html.length;
  return html.slice(ini, fim);
}

test('"O que coletar" fica no topo de Documentos, antes das listas', () => {
  const doc = secao('documentos', 'ativos');
  const regras = doc.indexOf('id="documentos-regras"');
  assert.ok(regras >= 0, 'bloco O que coletar ausente');
  for (const depois of ['id="document-notifications-list"', 'id="documents-list"']) {
    assert.ok(regras < doc.indexOf(depois), `O que coletar deveria vir antes de ${depois}`);
  }
  assert.ok(doc.includes('id="document-rules-config"'));
  assert.ok(doc.includes('id="save-document-rules"'));
});

test('todas as secoes tem blocos recolhiveis fechados por padrao', () => {
  const esperado = {
    inicio: ['fold-inicio-mercado', 'fold-inicio-varreduras'],
    documentos: ['fold-doc-guia', 'fold-doc-recentes'],
    ativos: ['fold-ativos-lista'],
    alertas: ['fold-alertas-limites', 'fold-alertas-oportunidades'],
    historico: ['fold-historico-operacoes', 'fold-historico-notificacoes'],
    configuracoes: ['fold-config-usuarios', 'fold-config-comandos',
                    'fold-config-mercado', 'fold-config-fontes',
                    'fold-config-armazenamento'],
  };
  const ordem = ['inicio', 'documentos', 'ativos', 'alertas', 'historico', 'configuracoes'];
  ordem.forEach((id, i) => {
    const trecho = secao(id, ordem[i + 1] || null);
    for (const fold of esperado[id]) {
      assert.ok(trecho.includes(`<details class="fold" id="${fold}">`),
        `${fold} ausente ou aberto em ${id}`);
    }
  });
  assert.ok(!/<details[^>]*\bopen\b/.test(html), 'nenhum bloco deve nascer aberto');
});

test('nenhum painel sumiu: ids essenciais continuam no HTML', () => {
  for (const id of ['metrics', 'main-market', 'timeline', 'health', 'workflow-runs',
                    'document-notifications-list', 'documents-list', 'document-rules-config',
                    'coverage-summary', 'assets-list', 'alerts-list', 'market-alerts-config',
                    'stock-opportunities-list', 'history-operations', 'history-notifications',
                    'api-token', 'users-list', 'fold-config-comandos', 'market-summary',
                    'sources-grid', 'storage-grid']) {
    assert.ok(html.includes(`id="${id}"`), `painel ${id} sumiu`);
  }
});

test('card "Atualizar status" removido e diagnostico sem duplicacao', () => {
  assert.ok(!js.includes("id:'status'"), 'card Atualizar status voltou');
  assert.ok(!js.includes('Atualizar status'), 'titulo do card voltou');
  assert.equal((html.match(/data-command="diagnostico_fontes"/g) || []).length, 0,
    'botao duplicado de diagnostico voltou ao HTML');
  assert.equal((js.match(/id:'diagnostico_fontes'/g) || []).length, 1,
    'card Diagnosticar fontes deve existir uma vez');
});

test('titulo de Usuarios nao esta duplicado', () => {
  assert.ok(!html.includes('<h3>Usuários e favoritos</h3>'));
  assert.equal((html.match(/Usuários, favoritos e alertas/g) || []).length, 1);
});

test('dialogo Buscar documentos avisa que salva a regra permanente', () => {
  assert.ok(html.includes('id="dialog-warning"'), 'aviso ausente do dialogo');
  assert.ok(html.includes('regra permanente de coleta'), 'texto do aviso ausente');
  assert.ok(js.includes("$('#dialog-warning')?.classList.toggle('hidden',!c.documentWorkflow)"),
    'aviso nao e exibido so no Buscar documentos');
});

test('salvamentos continuam nos mesmos endpoints', () => {
  for (const rota of ['/api/admin/settings/document-rules',
                      '/api/admin/settings/market-alerts',
                      '/api/admin/commands']) {
    assert.ok(js.includes(rota), `endpoint ${rota} sumiu do app.js`);
  }
});

test('cache do PWA subiu de versao e CSS compacto existe', () => {
  assert.ok(sw.includes('estrategia-fardada-central-v12'), 'cache nao foi bumpado');
  assert.ok(css.includes('.fold>summary'), 'estilo dos blocos recolhiveis ausente');
});

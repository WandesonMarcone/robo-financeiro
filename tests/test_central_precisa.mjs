// Bloco "Precisa de você" no Início da Central: as três filas de decisão
// do administrador (documentos em revisão, classificação de FII e
// cadastros) com contagem, lista e ação inline, estado zerado e
// desconectado sem quebrar. Rode com
// `node --test tests/test_central_precisa.mjs` (Node >= 18).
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

test('bloco Precisa de você fica no topo do Início', () => {
  const inicio = html.indexOf('<section id="inicio" class="view active">');
  const bloco = html.indexOf('id="precisa-de-voce"');
  assert.ok(inicio >= 0 && bloco > inicio, 'bloco ausente do Início');
  for (const depois of ['class="hero"', 'id="metrics"', 'id="timeline"']) {
    assert.ok(bloco < html.indexOf(depois, inicio),
      `Precisa de você deveria vir antes de ${depois}`);
  }
  assert.ok(html.includes('PRECISA DE VOCÊ'));
  assert.ok(html.includes('id="precisa-count"'));
  assert.ok(html.includes('id="precisa-list"'));
});

test('três cartões com contagem e ações inline', () => {
  for (const titulo of ['Documentos em revisão', 'Classificação de FII',
                        'Cadastros aguardando']) {
    assert.ok(js.includes(titulo), `cartão ${titulo} ausente`);
  }
  // Documento: Classificar (diálogo existente) + Salvar no Drive.
  assert.ok(js.includes('data-edit-document="${d.id}"'));
  assert.ok(js.includes('data-process-document="${d.id}">Salvar no Drive'));
  assert.ok(js.includes('precisaLeiturasIa(d)'), 'leituras da IA ausentes');
  // Classificação: quatro botões.
  for (const opcao of ["['papel','Papel']", "['tijolo','Tijolo']",
                       "['hibrido','Híbrido']", "['fof','FOF']"]) {
    assert.ok(js.includes(opcao), `opção ${opcao} ausente`);
  }
  assert.ok(js.includes('data-precisa-classificacao'));
  // Cadastro: aprovar/recusar com nome, e-mail e favoritos.
  assert.ok(js.includes('data-decisao="aprovar_cadastro"'));
  assert.ok(js.includes('data-decisao="rejeitar_cadastro"'));
  assert.ok(js.includes('precisaFavoritos(c)'));
});

test('ações chamam os endpoints certos', () => {
  assert.ok(js.includes("api('/api/admin/pendencias')"),
    'carga agregada de pendências ausente');
  assert.ok(js.includes("action:'responder_classificacao_fii'"));
  assert.ok(js.includes('pergunta_id:Number('));
  assert.ok(js.includes('usuario_id:Number('));
  assert.ok(js.includes("api('/api/admin/commands'"),
    'decisões devem ir por /api/admin/commands');
});

test('estado zerado e desconectado não quebram', () => {
  assert.ok(js.includes('Nada esperando você'));
  assert.ok(js.includes('precisa-vazio'));
  assert.ok(js.includes("count.textContent='Sem conexão'"));
  // refresh do Início carrega as pendências mesmo sem conexão.
  assert.ok(js.includes('async function refresh(){loadPendencias();'));
});

test('depois de decidir, a lista recarrega', () => {
  assert.ok(js.includes('loadPendencias();if(cadastro)loadUsersPanel()'));
  assert.ok(js.includes("loadDocuments();loadPendencias()"),
    'classificar documento deve atualizar as pendências');
});

test('cache do PWA subiu e CSS do bloco existe', () => {
  assert.ok(sw.includes('estrategia-fardada-central-v8'),
    'cache não foi bumpado');
  assert.ok(css.includes('.precisa-grid'));
  assert.ok(css.includes('.precisa-card'));
});

test('tipo do documento visível e rotulado no cartão', () => {
  // Rótulo explícito + tipo em destaque, em linha própria (não inline
  // sem rótulo ao lado do ticker, que o usuário não identificava).
  assert.ok(js.includes('<p class="precisa-tipo"><span>Tipo oficial</span>'),
    'rótulo Tipo oficial ausente');
  assert.ok(js.includes("esc(d.tipo||'Não classificado')"),
    'tipo oficial não renderizado com fallback');
  assert.ok(css.includes('.precisa-tipo strong'),
    'destaque visual do tipo ausente');
  // Leituras da IA rotuladas e divergência do oficial explícita.
  assert.ok(js.includes('ª leitura da IA: <strong>'),
    'leituras da IA sem rótulo/destaque');
  assert.ok(js.includes('A IA leu um tipo diferente do oficial'),
    'aviso de divergência ausente');
  assert.ok(js.includes('não opinou'),
    'confiança 0 deve ser explicada como não opinou');
  assert.ok(css.includes('.precisa-divergencia'));
});

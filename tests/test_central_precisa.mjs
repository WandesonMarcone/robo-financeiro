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
  // Veredito de saúde vem antes; hero e cartões soltos aposentados.
  assert.ok(html.indexOf('id="saude-veredito"', inicio) < bloco,
    'veredito de saúde deveria vir antes do Precisa de você');
  assert.ok(bloco < html.indexOf('id="timeline"', inicio),
    'Precisa de você deveria vir antes da timeline');
  assert.ok(!html.includes('class="hero"'), 'hero deveria ter saído');
  assert.ok(!html.includes('id="metrics"'), 'cartões soltos deveriam ter saído');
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
  assert.ok(sw.includes('estrategia-fardada-central-v13'),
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

test('cartão de documento tem links para analisar e assunto humano', () => {
  // Extrai as funções reais do app.js e executa com esc mínimo.
  const trecho = js.slice(js.indexOf('function precisaAssuntoHumano'),
                          js.indexOf('function precisaContextoClassificacao'));
  const esc = v => String(v ?? '').replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;').replaceAll('"', '&quot;');
  const { precisaAssuntoHumano, precisaLinksDocumento } =
    new Function('esc', trecho + ';return {precisaAssuntoHumano, precisaLinksDocumento};')(esc);

  // Origem FNET sem Drive: link rotulado em nova aba + aviso honesto.
  const semDrive = precisaLinksDocumento({ links: {
    origem_url: 'https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento?id=12345',
    origem_rotulo: 'Abrir origem B3/FNET', drive_url: '' } });
  assert.ok(semDrive.includes('href="https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento?id=12345"'));
  assert.ok(semDrive.includes('Abrir origem B3/FNET'));
  assert.ok(semDrive.includes('target="_blank"'));
  assert.ok(semDrive.includes('Ainda sem cópia no Drive'));

  // Com Drive: os dois links, distintos.
  const comDrive = precisaLinksDocumento({ links: {
    origem_url: 'https://www.rad.cvm.gov.br/x', origem_rotulo: 'Abrir origem CVM',
    drive_url: 'https://drive.google.com/file/d/abc/view' } });
  assert.ok(comDrive.includes('Abrir origem CVM'));
  assert.ok(comDrive.includes('Abrir no Drive'));
  assert.ok(!comDrive.includes('Ainda sem cópia'));

  // Sem link nenhum / esquema estranho: nada clicável inventado.
  const semLink = precisaLinksDocumento({ links: {
    origem_url: 'javascript:alert(1)', origem_rotulo: '', drive_url: '' } });
  assert.ok(!semLink.includes('href='));
  assert.ok(semLink.includes('Sem link registrado'));

  // Metadado interno não aparece cru, com ou sem backend novo.
  const cru = '2026-10-31 BACKFILL_GERENCIAL_ENTREGA:2026-12-04; Relatório gerencial outubro de 2026, fonte oficial FNET';
  for (const doc of [{ assunto: cru },
                     { assunto: cru, assunto_exibicao: 'Relatório gerencial outubro de 2026, fonte oficial FNET' }]) {
    const humano = precisaAssuntoHumano(doc);
    assert.ok(!humano.includes('BACKFILL'), 'código interno vazou');
    assert.ok(humano.includes('Relatório gerencial outubro de 2026'));
  }
  // Renderização usa os helpers e o visual novo existe.
  assert.ok(js.includes('precisaLinksDocumento(d)'));
  assert.ok(js.includes('precisaAssuntoHumano(d)'));
  assert.ok(!js.includes("esc(d.assunto)}"), 'assunto cru ainda renderizado');
  for (const classe of ['.precisa-doc-top', '.precisa-assunto',
                        '.precisa-links', '.precisa-link']) {
    assert.ok(css.includes(classe), `CSS ${classe} ausente`);
  }
});

test('fila vazia não aparece: só quem tem pendência (ou erro) renderiza', () => {
  // Executa o renderPendencias real com DOM mínimo.
  const trecho = js.slice(js.indexOf('function precisaLeiturasIa'),
                          js.indexOf('async function loadPendencias'));
  const esc = v => String(v ?? '').replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;').replaceAll('"', '&quot;');
  const montar = () => {
    const classes = new Set();
    const panel = { dataset: {}, classList: {
      toggle: (nome, ligar) => ligar ? classes.add(nome) : classes.delete(nome),
      remove: nome => classes.delete(nome), contains: nome => classes.has(nome) } };
    const box = { innerHTML: '' }, count = { textContent: '', className: '' };
    const $ = sel => ({ '#precisa-list': box, '#precisa-count': count,
                         '#precisa-de-voce': panel })[sel];
    const { renderPendencias } = new Function('$', 'esc', 'formatDate', 'formatDateTime',
      trecho + ';return {renderPendencias};')($, esc, v => String(v), v => String(v));
    return { renderPendencias, box, count, panel };
  };
  const doc = id => ({ id, ticker: 'HGLG11', tipo: 'Relatorio Gerencial',
    asset_type: 'FII', data_publicacao: '2026-10-31',
    assunto_exibicao: 'Relatório gerencial outubro de 2026, fonte oficial FNET',
    leituras_ia: { leituras: [{ tipo: 'Relatorio Gerencial', confianca: 92 }] },
    links: { origem_url: '', origem_rotulo: '',
             drive_url: 'https://drive.google.com/file/d/abc/view' } });

  // Caso do print: 2 documentos, classificação e cadastros zerados.
  let cenario = montar();
  cenario.renderPendencias({ documentos: [doc(1), doc(2)],
    classificacoes: [], cadastros: [], erros: {}, total: 2 });
  assert.ok(cenario.box.innerHTML.includes('Documentos em revisão'));
  assert.ok(!cenario.box.innerHTML.includes('Classificação de FII'),
    'fila zerada de classificação apareceu');
  assert.ok(!cenario.box.innerHTML.includes('Cadastros aguardando'),
    'fila zerada de cadastros apareceu');
  assert.ok(!cenario.box.innerHTML.includes('Nenhum'),
    'texto de fila vazia não deve existir');
  assert.ok(cenario.box.innerHTML.includes('precisa-grid-1'),
    'fila única deve usar grade de 1 coluna (itens lado a lado)');
  assert.equal(cenario.panel.dataset.filas, '1');
  assert.equal(cenario.count.textContent, '2 decisões');
  // Nada do cartão se perdeu no enxugamento.
  for (const trechoEsperado of ['Tipo oficial', 'Relatorio Gerencial',
      'Referência 2026-10-31', 'Relatório gerencial outubro de 2026',
      '1ª leitura da IA', 'Abrir no Drive', 'data-edit-document="1"',
      'data-process-document="1">Salvar no Drive']) {
    assert.ok(cenario.box.innerHTML.includes(trechoEsperado),
      `cartão perdeu: ${trechoEsperado}`);
  }

  // Tudo zerado: uma linha discreta, sem grade nem cartão.
  cenario = montar();
  cenario.renderPendencias({ documentos: [], classificacoes: [],
    cadastros: [], erros: {}, total: 0 });
  assert.ok(cenario.box.innerHTML.includes('Nada esperando você'));
  assert.ok(!cenario.box.innerHTML.includes('precisa-grid'));
  assert.ok(!cenario.box.innerHTML.includes('precisa-card'));
  assert.ok(cenario.panel.classList.contains('precisa-vazio'));
  assert.equal(cenario.count.textContent, 'Nada pendente');

  // Quando tiver, aparece: classificação sozinha e as três juntas.
  cenario = montar();
  cenario.renderPendencias({ documentos: [], cadastros: [], erros: {}, total: 1,
    classificacoes: [{ id: 7, ticker: 'RZTR11', contexto: {} }] });
  assert.ok(cenario.box.innerHTML.includes('Classificação de FII'));
  assert.ok(cenario.box.innerHTML.includes('data-precisa-classificacao="7"'));
  assert.ok(!cenario.box.innerHTML.includes('Documentos em revisão'));

  cenario = montar();
  cenario.renderPendencias({ documentos: [doc(1)], erros: {}, total: 3,
    classificacoes: [{ id: 7, ticker: 'RZTR11', contexto: {} }],
    cadastros: [{ id: 3, name: 'Maria', email: 'maria@exemplo.com', favorites: {} }] });
  assert.ok(cenario.box.innerHTML.includes('precisa-grid-3'));
  for (const titulo of ['Documentos em revisão', 'Classificação de FII',
                        'Cadastros aguardando']) {
    assert.ok(cenario.box.innerHTML.includes(titulo), `${titulo} sumiu`);
  }

  // Erro numa fila zerada continua visível — erro não é zero.
  cenario = montar();
  cenario.renderPendencias({ documentos: [], classificacoes: [], cadastros: [],
    erros: { classificacoes: 'Falha ao consultar classificações.' }, total: 0 });
  assert.ok(cenario.box.innerHTML.includes('Classificação de FII'));
  assert.ok(cenario.box.innerHTML.includes('Falha ao consultar classificações.'));
  assert.ok(!cenario.box.innerHTML.includes('Nada esperando você'));
  assert.ok(!cenario.box.innerHTML.includes('Documentos em revisão'));

  // CSS da grade proporcional e da linha única existe.
  for (const classe of ['.precisa-grid-1', '.precisa-grid-2', '.precisa-grid-3',
                        '.precisa-nada', '.precisa.precisa-vazio .panel-title']) {
    assert.ok(css.includes(classe), `CSS ${classe} ausente`);
  }
});

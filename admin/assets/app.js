const commands=[
 {id:'buscar_oportunidades',secao:'alertas',icon:'◎',title:'Varredura de ações e FIIs',desc:'Atualiza cotações, indicadores e oportunidades somente de ações e fundos imobiliários.'},
 {id:'atualizar_ativo',secao:'ativos',icon:'↻',title:'Atualizar ativo',desc:'Enfileira cotação e indicadores de uma ação ou FII específico.',ticker:true},
 {id:'coletar_fundamentos_valuation',secao:'ativos',icon:'∑',title:'Fundamentos para valuation',desc:'Busca de 3 a 5 anos de DFP, ITR, lucros, caixa, dívida, LPA, DPA, payout e cobertura dos métodos. Roda isoladamente no GitHub Actions.',ticker:true,period:true},
 {id:'buscar_documentos_workflow',secao:'documentos',icon:'▤',title:'Buscar documentos',desc:'Escolha ações, FIIs, tipos de documento e quantidade de dias; depois execute o workflow completo.',documentWorkflow:true},
 {id:'corrigir_taxonomia_fiis',secao:'configuracoes',icon:'◈',title:'Corrigir setores dos FIIs',desc:'Recupera tipo e segmento dos FIIs N/A com fonte estruturada; não inventa classificações.'},
 {id:'buscar_gerencial_historico_fii',secao:'documentos',icon:'↺',title:'Backfill de gerenciais de FIIs',desc:'Busca relatórios gerenciais de FIIs de dias anteriores (1 a 30), ignorando só nesta operação a trava de data mínima. Escopo: todos os FIIs acompanhados; documentos já salvos não duplicam.',period:true},
 {id:'processar_acoes_ia',secao:'documentos',icon:'✦',title:'Classificar ações com IA',desc:'Classifica e organiza documentos de ações com IA.'},
 {id:'processar_pendentes_acao',secao:'documentos',icon:'✓',title:'Processar pendentes de uma ação',desc:'Classifica somente os PDFs PENDENTE_ACAO do ticker informado; não faz nova varredura.',ticker:true},
 {id:'processar_pendentes_fii',secao:'documentos',icon:'✓',title:'Processar pendentes de um FII',desc:'Classifica somente os documentos PENDENTE do FII informado; não faz nova varredura.',ticker:true},
 {id:'gerar_resumos_ia',secao:'configuracoes',icon:'✧',title:'Gerar resumos por IA',desc:'Substitui os resumos atuais dos ativos.'},
 {id:'alimentar_ia',secao:'configuracoes',icon:'◌',title:'Alimentar base de IA',desc:'Processa documentos pendentes na base de conhecimento.'},
 {id:'auditar_drive',secao:'configuracoes',icon:'▣',title:'Auditar Google Drive',desc:'Confere organização e documentos da base.'},
 {id:'diagnostico_fontes',secao:'configuracoes',icon:'◎',title:'Diagnosticar fontes',desc:'Testa fornecedores de dados e indisponibilidades.'}
];
const DEFAULT_API='https://robo-fii-v2.onrender.com';
// Expiração do token guardado (auditoria 15/12/2026): sessão vale 12h e
// "manter conectado" vale 30 dias; vencido (ou salvo antes desta regra, sem
// carimbo), o token é apagado e precisa ser colado de novo. É mitigação de
// aparelho esquecido/roubado — quem copiar o valor do token não é barrado
// por isto; a troca por login individual é decisão separada.
const SESSAO_MS=12*60*60*1000,LEMBRADO_MS=30*24*60*60*1000;
function tokenValido(storage){const expira=Number(storage.getItem('roboTokenExpiraEm')||0);if(storage.getItem('roboToken')&&expira>Date.now())return storage.getItem('roboToken');storage.removeItem('roboToken');storage.removeItem('roboTokenExpiraEm');return ''}
const savedApi=localStorage.getItem('roboApi')||'';
const savedToken=tokenValido(localStorage);
const state={api:sessionStorage.getItem('roboApi')||savedApi||DEFAULT_API,token:tokenValido(sessionStorage)||savedToken||'',documentWindowDays:30};
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
const esc=v=>String(v??'').replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
function setConnection(type,text){const e=$('#connection');e.className='status '+type;e.textContent='● '+text}
function view(id){$$('.view').forEach(x=>x.classList.toggle('active',x.id===id));$$('.nav').forEach(x=>x.classList.toggle('active',x.dataset.view===id));const label=$(`.nav[data-view="${id}"] span`);if(label)$('#page-title').textContent=label.textContent;window.scrollTo({top:0,behavior:'instant'})}
function closeMobileDrawer(){const sidebar=$('.sidebar');sidebar?.classList.remove('open');document.body.classList.remove('drawer-open');$('.mobile-backdrop')?.classList.remove('visible')}
function openView(id){view(id);closeMobileDrawer();if(id==='inicio')refresh();if(id==='documentos'){loadDocuments();loadDocumentRules()}if(id==='ativos'){loadAssets();loadCoverage()}if(id==='alertas'){loadAlerts();loadMarketAlerts();loadStockOpportunities()}if(id==='historico')loadHistory();if(id==='configuracoes'){loadUsersPanel();loadMarket();loadSources()}}
const mobileBackdrop=document.createElement('button');mobileBackdrop.type='button';mobileBackdrop.className='mobile-backdrop';mobileBackdrop.setAttribute('aria-label','Fechar menu');mobileBackdrop.onclick=closeMobileDrawer;document.body.append(mobileBackdrop);
document.addEventListener('click',event=>{const toggle=event.target.closest('.mobile-menu');if(toggle){event.preventDefault();event.stopImmediatePropagation();const aberto=$('.sidebar')?.classList.toggle('open');document.body.classList.toggle('drawer-open',Boolean(aberto));mobileBackdrop.classList.toggle('visible',Boolean(aberto));return}const nav=event.target.closest('.nav');if(nav){event.preventDefault();event.stopImmediatePropagation();openView(nav.dataset.view);return}const go=event.target.closest('[data-go]');if(go){event.preventDefault();event.stopImmediatePropagation();openView(go.dataset.go)}},true);
// Fase 4 (11/12/2026): grade dissolvida — cada comando mora na seção
// do assunto dele e aparece uma vez só; Configurações fica com os técnicos.
function renderCommands(){$$('[data-command-grid]').forEach(grid=>{grid.innerHTML=commands.filter(c=>c.secao===grid.dataset.commandGrid).map(c=>`<article class="command"><span class="command-icon">${c.icon}</span><h3>${c.title}</h3><p>${c.desc}</p><button data-command="${c.id}">Executar →</button></article>`).join('')})}
function dialog(action){const c=commands.find(x=>x.id===action);if(!c)return;$('#dialog-title').textContent=c.title;$('#dialog-description').textContent=c.desc;$('#command-action').value=c.id;$('#ticker-field').classList.toggle('hidden',!c.ticker);$('#period-field').classList.toggle('hidden',!c.period);$('#document-workflow-fields').classList.toggle('hidden',!c.documentWorkflow);$('#dialog-warning')?.classList.toggle('hidden',!c.documentWorkflow);$('#command-dialog').style.width=c.documentWorkflow?'min(720px,94vw)':'';$('#ticker').required=!!c.ticker;$('#period').placeholder=action==='coletar_fundamentos_valuation'?'3, 4 ou 5 anos':action==='buscar_gerencial_historico_fii'?'Dias para trás (1 a 30)':'Ex.: 2026 ou 60';if(action==='coletar_fundamentos_valuation')$('#period').value='5';if(action==='buscar_gerencial_historico_fii')$('#period').value='30';$('#command-result').textContent='';$('#command-dialog').showModal();if(c.documentWorkflow)prepareDocumentWorkflow()}

function toggleDocumentClassFields(){
  ['ACAO','FII'].forEach(classe=>{const checked=$(`[data-document-class="${classe}"]`).checked;const field=$(`[data-document-options="${classe}"]`);field.classList.toggle('hidden',!checked);field.querySelectorAll('input').forEach(input=>input.disabled=!checked)})
}
async function prepareDocumentWorkflow(){
  const box=$('#document-workflow-types'),status=$('#document-workflow-status');status.textContent='Carregando configuração…';status.className='status neutral';
  try{const data=await api('/api/admin/settings/document-rules');const labels={ACAO:'Ações',FII:'Fundos imobiliários'};box.innerHTML=['ACAO','FII'].map(classe=>{const regra=data.rules?.[classe]||{days:30,types:[]},available=data.available?.[classe]||[];return `<fieldset data-document-options="${classe}"><legend>${labels[classe]}</legend>${available.map(tipo=>`<label><input type="checkbox" data-workflow-type="${classe}" value="${esc(tipo)}" ${(regra.types||[]).includes(tipo)?'checked':''}> ${esc(tipo)}</label>`).join('')}</fieldset>`}).join('');const days=Number(data.rules?.ACAO?.days||data.rules?.FII?.days||30);$('#document-workflow-days').value=days;$('#document-workflow-days').min=data.min_days||1;$('#document-workflow-days').max=data.max_days||365;$$('[data-document-class]').forEach(input=>input.checked=false);toggleDocumentClassFields();status.textContent='Primeiro selecione Ações, Fundos imobiliários ou os dois.';status.className='status ok'}catch(e){box.innerHTML='<p class="empty">Não foi possível carregar os tipos.</p>';status.textContent=e.message;status.className='status error'}
}
async function api(path,opts={}){if(!state.api||!state.token)throw new Error('Conecte a API administrativa antes de executar.');const r=await fetch(state.api.replace(/\/$/,'')+path,{...opts,headers:{'Content-Type':'application/json','Authorization':'Bearer '+state.token,...opts.headers}});const j=await r.json().catch(()=>({message:'Resposta inválida da API.'}));if(!r.ok)throw new Error(j.message||'Falha de conexão.');return j}
async function loadMarketAlerts(){const box=$('#market-alerts-config'),status=$('#market-alerts-status');if(!state.api||!state.token){status.textContent='Conecte o painel para consultar';status.className='status neutral';return}try{const data=await api('/api/admin/settings/market-alerts'),cfg=data.config||{};const labels={ACAO:'Ações',FII:'FIIs',ETF:'ETFs',BDR:'BDRs'};box.innerHTML=['ACAO','FII','ETF','BDR'].map(classe=>{const x=cfg[classe]||{};return `<fieldset><legend>${labels[classe]}</legend><label>Alta diária (%)<input type=number min=0.1 max=100 step=0.1 data-alert-class=\"${classe}\" data-alert-field=\"daily_up\" value=\"${Number(x.daily_up)||0}\"></label><label>Queda diária (%)<input type=number min=0.1 max=100 step=0.1 data-alert-class=\"${classe}\" data-alert-field=\"daily_down\" value=\"${Number(x.daily_down)||0}\"></label><label>Movimento semanal (%)<input type=number min=0.1 max=100 step=0.1 data-alert-class=\"${classe}\" data-alert-field=\"weekly\" value=\"${Number(x.weekly)||0}\"></label><label><input type=checkbox data-alert-class=\"${classe}\" data-alert-field=\"enabled\" ${x.enabled?'checked':''}> Ativo</label></fieldset>`}).join('')+`<fieldset><legend>Regras gerais</legend><label>Multiplicador extraordinário<input type=number min=1 max=5 step=0.1 data-alert-global=\"extraordinary_multiplier\" value=\"${Number(cfg.global?.extraordinary_multiplier)||2}\"></label><label>Limite do resumo antigo do catálogo (varredura ampla envia todos)<input type=number min=1 max=20 step=1 data-alert-global=\"weekly_top_n\" value=\"${Number(cfg.global?.weekly_top_n)||2}\"></label><label><input type=checkbox data-alert-global=\"admin_all_market\" ${cfg.global?.admin_all_market?'checked':''}> Administrador recebe todo o mercado</label><label><input type=checkbox data-alert-global=\"users_holdings_only\" ${cfg.global?.users_holdings_only?'checked':''}> Usuários recebem somente ativos da carteira</label><label><input type=checkbox data-alert-global=\"users_extraordinary\" ${cfg.global?.users_extraordinary?'checked':''}> Usuários recebem alertas extraordinários</label></fieldset><fieldset><legend>Filtros da varredura de toda a bolsa</legend><label>Preço mínimo (R$)<input type=number min=0.01 max=1000000 step=0.01 data-alert-global="min_price" value="${Number(cfg.global?.min_price ?? 1)}"></label><label>Volume estimado mínimo (R$)<input type=number min=0 max=1000000000 step=1000 data-alert-global="min_volume" value="${Number(cfg.global?.min_volume ?? 100000)}"></label><p>A brapi não informa o número de negócios na listagem ampla. Os filtros de preço, volume estimado e porcentagens se aplicam a ações e FIIs.</p></fieldset>`;status.textContent='Limites carregados';status.className='status ok'}catch(e){status.textContent=e.message;status.className='status error'}}
async function saveMarketAlerts(){const status=$('#market-alerts-status'),config={ACAO:{},FII:{},ETF:{},BDR:{},global:{}};$$('[data-alert-class]').forEach(x=>{const c=x.dataset.alertClass,f=x.dataset.alertField;config[c][f]=x.type==='checkbox'?x.checked:Number(x.value)});$$('[data-alert-global]').forEach(x=>{config.global[x.dataset.alertGlobal]=x.type==='checkbox'?x.checked:Number(x.value)});try{await api('/api/admin/settings/market-alerts',{method:'POST',body:JSON.stringify({config})});status.textContent='Alertas salvos no Neon';status.className='status ok'}catch(e){status.textContent=e.message;status.className='status error'}}
// Tipos de documento agrupados por utilidade real neste sistema
// (auditoria 11/12/2026): nem todo tipo do FNET/CVM importa. Só
// relatório gerencial e fato relevante (ações: também release de
// resultados) ganham texto profundo/extração de IA; os demais, se
// marcados, são baixados, classificados por IA (custo por documento)
// e arquivados no Drive sem extração. A camada orienta a escolha na
// tela; a regra salva continua sendo só dias + tipos por classe.
const DOC_LAYERS=[
 {id:'essencial',title:'Essencial',desc:'Sem ele o sistema perde dado que usa.'},
 {id:'recomendado',title:'Recomendado',desc:'Valor claro para acompanhar o ativo.'},
 {id:'opcional',title:'Opcional / arquivo',desc:'Só guarda o documento; sem extração automática hoje.'},
 {id:'ruido',title:'Ruído',desc:'Muito volume, pouco valor; normalmente deixe desmarcado.'}
];
const DOC_TYPE_META={
 FII:{
  'relatorio gerencial':['essencial','Mensal. Fonte da extração de IA: WALT, vacância, inquilinos e alavancagem.'],
  'fato relevante':['essencial','Evento material do fundo; ganha texto profundo para a IA e alerta.'],
  'informe mensal':['essencial','Mensal. Composição, patrimônio e cotas declarados à CVM.'],
  'aviso aos cotistas':['essencial','Avisos do administrador, incl. distribuição e emissões.'],
  'rendimentos':['essencial','Anúncio mensal da distribuição por cota.'],
  'comunicado ao mercado':['recomendado','Evento relevante que não virou fato relevante.'],
  'nova emissao de cotas':['recomendado','Oferta nova: diluição, preço e cronograma da emissão.'],
  'demonstracoes financeiras':['recomendado','Anual auditado: balanço e resultado do fundo.'],
  'informe trimestral':['recomendado','Composição trimestral detalhada da carteira.'],
  'laudo de avaliacao':['recomendado','Avaliação dos imóveis; base do valor patrimonial.'],
  'alteracao de regulamento':['recomendado','Mudança de regra, taxa ou política do fundo.'],
  'regulamento':['recomendado','Documento-base: mandato, taxas e regras do fundo.'],
  'apresentacao trimestral de resultados':['opcional','Rara em FII no FNET; o gerencial mensal já cobre.'],
  'relatorio anual':['opcional','Resumo do ano; redundante com gerenciais e DF.'],
  'relatorio do administrador':['opcional','Prestação anual do administrador.'],
  'prospecto':['opcional','Documento da oferta; útil só durante emissão.'],
  'relatorio do representante de cotistas':['opcional','Relato anual do representante dos cotistas.'],
  'carta consulta':['opcional','Consulta formal de deliberação sem assembleia.'],
  'rentabilidade':['opcional','Lâmina de rentabilidade; redundante com o informe.'],
  'edital de convocacao':['ruido','Convocação de assembleia; a decisão vem na ata.'],
  'boletim de voto a distancia':['ruido','Formulário de voto; sem valor analítico.'],
  'ata de assembleia':['ruido','Registro da assembleia; sobrepõe Assembleia Geral.'],
  'assembleia geral':['ruido','Documentos da assembleia; sobrepõe a ata.'],
  'sumario das decisoes':['ruido','Resumo do que a assembleia decidiu.'],
  'proposta do administrador':['ruido','Pauta proposta para a assembleia.'],
  'oferta publica':['ruido','Sobrepõe Nova Emissão de Cotas.'],
  'proposta emissao de cotas':['ruido','Sobrepõe Nova Emissão de Cotas.']
 },
 ACAO:{
  'fato relevante':['essencial','Evento material da empresa; ganha texto profundo para a IA.'],
  'aviso aos acionistas':['essencial','Dividendos, JCP e outros avisos ao acionista.'],
  'demonstracoes financeiras':['essencial','ITR/DFP: resultado trimestral e anual oficial.'],
  'apresentacao de resultados':['essencial','Release de resultados; ganha texto profundo para a IA.'],
  'comunicado ao mercado':['recomendado','Evento relevante que não virou fato relevante.'],
  'edital de convocacao':['ruido','Convocação de assembleia; a decisão vem na ata.'],
  'boletim de voto a distancia':['ruido','Formulário de voto; sem valor analítico.']
 }
};
const docNorm=x=>String(x??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim();
function docTypeMeta(tipo,classe){
 const meta=(DOC_TYPE_META[classe]||{})[docNorm(tipo)];
 return meta?{layer:meta[0],desc:meta[1]}:{layer:'opcional',desc:'Documento guardado no arquivo; sem extração automática hoje.'};
}
function recommendedDocTypes(tipos,classe){
 return (tipos||[]).filter(tipo=>['essencial','recomendado'].includes(docTypeMeta(tipo,classe).layer));
}
function renderDocumentRulesHtml(data){
 const labels={ACAO:'Ações',FII:'Fundos imobiliários'};
 const cards=Object.entries(data.available||{}).map(([classe,tipos])=>{
  const regra=data.rules?.[classe]||{days:30,types:[]};
  const marcados=new Set((regra.types||[]).map(docNorm));
  const grupos=DOC_LAYERS.map(camada=>{
   const itens=tipos.filter(tipo=>docTypeMeta(tipo,classe).layer===camada.id);
   if(!itens.length)return '';
   const linhas=itens.map(tipo=>{
    const meta=docTypeMeta(tipo,classe);
    return `<label class="doc-type" data-doc-search-text="${esc(docNorm(tipo+' '+meta.desc))}"><input type="checkbox" data-rule-type="${esc(classe)}" data-rule-layer="${camada.id}" value="${esc(tipo)}" ${marcados.has(docNorm(tipo))?'checked':''}><span><b>${esc(tipo)}</b><small>${esc(meta.desc)}</small></span></label>`;
   }).join('');
   const marcadosCamada=itens.filter(tipo=>marcados.has(docNorm(tipo))).length;
   return `<details class="doc-layer" data-doc-layer="${camada.id}" data-doc-layer-class="${esc(classe)}"><summary class="doc-layer-summary"><label class="doc-layer-select" title="Selecionar todos os tipos de ${esc(camada.title)}"><input type="checkbox" data-doc-layer-toggle="${esc(classe)}" data-doc-layer-id="${camada.id}" aria-label="Selecionar todos os tipos de ${esc(camada.title)} em ${esc(labels[classe]||classe)}" ${marcadosCamada===itens.length?'checked':''}></label><span class="doc-layer-title"><b>${camada.title}</b><small>${camada.desc}</small></span><span class="status neutral doc-layer-counter" data-doc-layer-counter="${esc(classe)}:${camada.id}">${marcadosCamada} de ${itens.length} marcados</span><span class="fold-hint" aria-hidden="true"></span></summary><div class="doc-layer-items">${linhas}</div></details>`;
  }).join('');
  return `<fieldset class="doc-rules-card" data-doc-card="${esc(classe)}"><legend>${esc(labels[classe]||classe)}</legend><label>Dias da varredura<input type="number" min="${data.min_days||1}" max="${data.max_days||365}" data-doc-days="${esc(classe)}" value="${Number(regra.days)||30}"></label><div class="doc-rules-toolbar"><span class="status neutral" data-doc-counter="${esc(classe)}"></span><button type="button" class="secondary" data-doc-action="recommended" data-doc-class="${esc(classe)}">Selecionar recomendados</button><button type="button" class="secondary" data-doc-action="clear" data-doc-class="${esc(classe)}">Limpar</button></div><input type="search" data-doc-search="${esc(classe)}" placeholder="Buscar tipo de documento" aria-label="Buscar tipo de documento em ${esc(labels[classe]||classe)}">${grupos}</fieldset>`;
 }).join('');
 return `<div class="doc-rules-grid">${cards}</div>`;
}
function docLayerState(boxes){
 const total=boxes.length,marcados=boxes.filter(x=>x.checked).length;
 return {total,marcados,todos:total>0&&marcados===total,nenhum:marcados===0,parcial:marcados>0&&marcados<total};
}
function applyDocLayerSelection(boxes,checked){
 boxes.forEach(x=>{x.checked=Boolean(checked)});
 return docLayerState(boxes);
}
function updateDocRuleCounters(){
 $$('[data-doc-counter]').forEach(contador=>{
  const classe=contador.dataset.docCounter;
  const boxes=$$(`[data-rule-type="${classe}"]`);
  contador.textContent=`${boxes.filter(x=>x.checked).length} de ${boxes.length} tipos marcados`;
 });
 $$('[data-doc-layer-toggle]').forEach(toggle=>{
  const classe=toggle.dataset.docLayerToggle,camada=toggle.dataset.docLayerId;
  const boxes=$$(`[data-rule-type="${classe}"][data-rule-layer="${camada}"]`);
  const estado=docLayerState(boxes);
  toggle.checked=estado.todos;
  toggle.indeterminate=estado.parcial;
  const contador=$(`[data-doc-layer-counter="${classe}:${camada}"]`);
  if(contador)contador.textContent=`${estado.marcados} de ${estado.total} marcados`;
 });
}
function bindDocumentRules(box){
 box.querySelectorAll('[data-doc-action]').forEach(botao=>{
  botao.addEventListener('click',()=>{
   const classe=botao.dataset.docClass;
   const boxes=$$(`[data-rule-type="${classe}"]`);
   const recomendados=new Set(recommendedDocTypes(boxes.map(x=>x.value),classe).map(docNorm));
   boxes.forEach(x=>{x.checked=botao.dataset.docAction==='recommended'&&recomendados.has(docNorm(x.value))});
   updateDocRuleCounters();
  });
 });
 box.querySelectorAll('[data-doc-layer-toggle]').forEach(toggle=>{
  // Clicar na caixinha seleciona a camada sem abrir/fechar o bloco.
  toggle.closest('.doc-layer-select')?.addEventListener('click',event=>event.stopPropagation());
  toggle.addEventListener('click',event=>event.stopPropagation());
  toggle.addEventListener('change',()=>{
   const classe=toggle.dataset.docLayerToggle,camada=toggle.dataset.docLayerId;
   applyDocLayerSelection($$(`[data-rule-type="${classe}"][data-rule-layer="${camada}"]`),toggle.checked);
   updateDocRuleCounters();
  });
 });
 box.querySelectorAll('[data-doc-search]').forEach(busca=>{
  busca.addEventListener('input',()=>{
   const termo=docNorm(busca.value);
   const card=busca.closest('[data-doc-card]');
   card.querySelectorAll('.doc-type').forEach(linha=>{
    linha.classList.toggle('hidden',Boolean(termo)&&!linha.dataset.docSearchText.includes(termo));
   });
   card.querySelectorAll('[data-doc-layer]').forEach(grupo=>{
    const visiveis=[...grupo.querySelectorAll('.doc-type')].some(linha=>!linha.classList.contains('hidden'));
    grupo.classList.toggle('hidden',!visiveis);
    // Busca revela o resultado: abre camada com match; ao limpar,
    // volta tudo minimizado, como o painel abre.
    grupo.open=Boolean(termo)&&visiveis;
   });
  });
 });
 box.querySelectorAll('[data-rule-type]').forEach(x=>x.addEventListener('change',updateDocRuleCounters));
 updateDocRuleCounters();
}
async function loadDocumentRules(){
 const box=$('#document-rules-config'),status=$('#document-rules-status');
 if(!state.api||!state.token)return;
 try{
  const data=await api('/api/admin/settings/document-rules');
  box.innerHTML=renderDocumentRulesHtml(data);
  bindDocumentRules(box);
  status.textContent='Regras carregadas — a tela mostra o que está salvo; nada muda até salvar.';
  status.className='status ok';
 }catch(e){status.textContent=e.message;status.className='status error'}
}
async function saveDocumentRules(){const status=$('#document-rules-status'),rules={ACAO:{days:30,types:[]},FII:{days:30,types:[]}};$$('[data-doc-days]').forEach(x=>rules[x.dataset.docDays].days=Number(x.value));$$('[data-rule-type]:checked').forEach(x=>rules[x.dataset.ruleType].types.push(x.value));try{await api('/api/admin/settings/document-rules',{method:'POST',body:JSON.stringify({rules})});status.textContent='Regras salvas no Neon';status.className='status ok'}catch(e){status.textContent=e.message;status.className='status error'}}
$('#save-market-alerts').onclick=saveMarketAlerts;


$('#save-document-rules')?.addEventListener('click',saveDocumentRules);
let assetCategory='TODOS';
async function loadAssets(){if(!state.api||!state.token){view('configuracoes');return}try{const q=$('#asset-search').value.trim();$('#instrument-register').classList.toggle('hidden',!['ETF','BDR'].includes(assetCategory));if(['ETF','BDR'].includes(assetCategory)){const data=await api('/api/admin/instruments?type='+assetCategory);const rows=(data.instruments||[]).filter(x=>!q||String(x.ticker).includes(q)||String(x.nome||'').toUpperCase().includes(q.toUpperCase()));$('#assets-count').textContent=`${rows.length} ${assetCategory}s`;$('#assets-list').innerHTML=rows.map(instrumentRow).join('')||`<p class="empty">Nenhum ${assetCategory} acompanhado ainda.</p>`;return}if(assetCategory==='MERCADO'){const data=await api('/api/admin/market');const series=data.series||[],treasury=data.treasury||[];$('#assets-count').textContent=`${series.length+treasury.length} referências`;$('#assets-list').innerHTML=[...series.map(s=>`<article class="asset-chip"><b>${esc(s.nome)}</b><small>${marketNumber(s.valor,s.codigo)} · ref. ${formatDate(s.referencia_em)}</small><small>${esc(s.fonte)}</small></article>`),...treasury.map(t=>`<article class="asset-chip"><b>${esc(t.nome_titulo)} ${t.vencimento?formatDate(t.vencimento):''}</b><small>${t.taxa_compra!==null?Number(t.taxa_compra).toFixed(3)+'% a.a.':'Taxa não informada'} · ${formatDate(t.referencia_em)}</small><small>${esc(t.fonte||'Tesouro Direto')}</small></article>`)].join('')||'<p class="empty">Nenhuma referência de mercado foi coletada ainda.</p>';return}const p=new URLSearchParams();if(q)p.set('q',q);if(['ACAO','FII'].includes(assetCategory))p.set('type',assetCategory);renderAssets(await api('/api/admin/assets?'+p.toString()))}catch(e){$('#assets-list').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
function formatValue(v){if(v===null||v===undefined||v==='')return '—';if(typeof v==='number')return new Intl.NumberFormat('pt-BR',{maximumFractionDigits:2}).format(v);return esc(v)}
    function renderAssetDetail(d){
      const data=d.financial||{},scan=d.last_scan;
      const capital=d.share_capital;
      const capitalPanel=capital?`<section class="panel"><p class="eyebrow">CAPITAL SOCIAL</p><h3>Quantidade de ações</h3><div class="data-field"><span>Ações do ticker</span><b>${formatValue(capital.ticker_shares)}</b></div><div class="data-field"><span>Total de ações da empresa</span><b>${formatValue(capital.company_shares)}</b></div><p class="help">${capital.reference_date?`Ref. ${formatDate(capital.reference_date)} · ${esc(capital.source||'')}`:'Pendente de conciliação oficial'} · Total Yahoo, quando indicado, é estimado; não equivale ao capital emitido.</p></section>`:'';
      const fields=(data.campos||[]).map(x=>`<div class="data-field"><span>${esc(x[0])}</span><b>${formatValue(x[1])}</b></div>`).join('')||'<p class="empty">Ainda não há indicadores disponíveis para este ativo.</p>';
      const docs=(d.documents||[]).map(x=>`<div class="detail-doc"><div><b>${esc(x.tipo)}</b><small>${formatDate(x.data_publicacao)} · ${esc(x.status)}</small></div>${x.url?`<a class="document-link" href="${esc(x.url)}" target="_blank" rel="noopener">Abrir PDF ↗</a>`:'<span class="empty">Sem link</span>'}</div>`).join('')||'<p class="empty">Nenhum documento registrado.</p>';
      const coverage=(d.valuation_coverage||[]).map(x=>{const cls=['PRONTO','PREMISSAS_NECESSARIAS'].includes(x.status)?'ok':x.status==='NAO_APLICAVEL'?'neutral':'error';const missing=(x.missing||[]).length?`<small>Faltam: ${esc(x.missing.join(', '))}</small>`:'';return `<div class="data-field"><span>${esc(x.method.replaceAll('_',' '))}<small>${x.years||0} ano(s) · ${esc(x.note||'')}</small>${missing}</span><b class="${cls}">${esc(x.status)}</b></div>`}).join('')||'<p class="empty">A cobertura ainda não foi calculada. Execute “Fundamentos para valuation”.</p>';
      const days=Number(state.documentWindowDays)||30;
      const period=`<label>Período da busca<select id="asset-period"><option value="${days}" selected>Últimos ${days} dias</option></select></label>`;
      const process=(d.pending_documents>0)?`<button class="secondary" data-detail-process="${esc(d.ticker)}">Processar ${d.pending_documents} pendente(s) no Drive</button>`:'';
      $('#asset-detail-content').innerHTML=`<p class="eyebrow">FICHA ADMINISTRATIVA</p><h2>${esc(d.ticker)} <span class="status neutral">${esc(d.tipo)}</span></h2><p class="help">Ações executadas aqui ficam vinculadas a este ativo no histórico.</p><div class="asset-detail-actions">${period}<button class="primary" data-detail-scan="${esc(d.ticker)}">Buscar documentos deste ativo</button>${process}<button class="secondary" data-detail-update="${esc(d.ticker)}">Atualizar dados do ativo</button><button class="secondary" data-detail-fundamentals="${esc(d.ticker)}">Buscar 5 anos para valuation</button></div><p id="asset-detail-result" class="asset-detail-result"></p>${capitalPanel}<div class="asset-detail-grid"><section class="panel"><p class="eyebrow">DADOS BUSCADOS</p><h3>Indicadores mais recentes</h3><p class="help">${esc(data.fonte_mercado||'Sem fonte de mercado disponível')}${data.mercado_atualizado_em?` · última atualização: ${esc(data.mercado_atualizado_em)}`:''}. Dados oficiais no Neon: referência ${formatDate(data.data_referencia)}${data.data_coleta?` · coleta: ${formatDateTime(data.data_coleta)}`:''}.</p>${fields}</section><section class="panel"><p class="eyebrow">VARREDURA</p><h3>Última execução registrada</h3><p class="help">${scan?`${esc(scan.type)} · ${esc(scan.status)} · ${formatDateTime(scan.finished_at||scan.at)}`:'Ainda não há varredura individual registrada neste histórico.'}</p><p class="help">Atualização pelo GitHub só é concluída após o workflow confirmar sucesso.</p><p class="eyebrow" style="margin-top:18px">DOCUMENTOS</p><h3>${d.documents_total||0} registrados</h3><div>${docs}</div></section></div><section class="panel"><p class="eyebrow">COBERTURA DE VALUATION</p><h3>Métodos liberados e bloqueados</h3><p class="help">“Premissas necessárias” significa que os fatos históricos existem, mas a Carteira ainda precisa da taxa de desconto, crescimento ou margem de segurança.</p>${coverage}</section>`;
    }
function renderManualClassification(d){const manual=d.manual_classification||{},actions=$('.asset-detail-actions');if(!actions)return;const b=document.createElement('button');b.className='secondary';b.textContent='Editar classificação';b.dataset.detailClassification=d.ticker;b.dataset.classe=manual.classe||'';b.dataset.segmento=manual.segmento||'';b.dataset.estrategia=manual.estrategia||'';actions.append(b);if(manual.classe||manual.segmento||manual.estrategia){const p=document.createElement('p');p.className='help';p.innerHTML=`<b>Classificação manual bloqueada:</b> ${esc([manual.classe,manual.segmento,manual.estrategia].filter(Boolean).join(' · '))}. Não será substituída por coleta automática.`;actions.after(p)}}
async function openAsset(ticker){if(!state.api||!state.token){view('configuracoes');return}$('#asset-detail-content').innerHTML='<p class="empty">Carregando ficha do ativo…</p>';$('#asset-dialog').showModal();try{const d=await api('/api/admin/assets/'+encodeURIComponent(ticker));renderAssetDetail(d);renderManualClassification(d)}catch(e){$('#asset-detail-content').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
async function executeAssetAction(action,ticker){const result=$('#asset-detail-result');const period=$('#asset-period')?.value||'';result.textContent='Enviando comando…';try{const r=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action,ticker,period})});result.textContent='✓ '+(r.message||'Comando iniciado.');setTimeout(()=>openAsset(ticker),1300)}catch(e){result.textContent='⚠ '+e.message}}
function formatDate(value){if(!value)return 'Data não informada';const raw=String(value);const d=new Date(raw.includes('T')?raw:`${raw}T00:00:00`);return Number.isNaN(d.getTime())?esc(raw):d.toLocaleDateString('pt-BR')}
function documentLinks(d){const drive=d.url?`<a class="document-link" href="${esc(d.url)}" target="_blank" rel="noopener">Abrir no Drive ↗</a>`:'';const origin=!d.url&&d.origin_url?`<a class="document-link" href="${esc(d.origin_url)}" target="_blank" rel="noopener">Abrir origem ${esc(d.origin)} ↗</a>`:'';return `${drive||origin||'<span class="empty">Origem não registrada</span>'}<small class="help">${esc(d.origin||'Origem não registrada')}${d.id_origem?` · ID ${esc(d.id_origem)}`:''}</small>`}
function renderDocuments(payload,title='Documentos recentes'){const docs=payload.documents||[];$('#documents-title').textContent=title;$('#documents-count').textContent=`${payload.total??docs.length} documento(s)`;$('#documents-count').className='status ok';$('#documents-list').className='documents-list';$('#documents-list').innerHTML=docs.map(d=>{const status=String(d.status).toUpperCase(),pendente=['PENDENTE','PENDENTE_ACAO'].includes(status),revisao=status==='AGUARDANDO_REVISAO';const action=pendente?`<button class="document-link" data-process-document="${d.id}">Salvar no Drive</button>`:'';const classify=(pendente||revisao)?`<button class="document-link" data-edit-document="${d.id}" data-current-type="${esc(d.tipo)}" data-asset-type="${esc(d.asset_type)}" data-ticker="${esc(d.ticker)}">Classificar</button>`:'';return `<article class="document-row"><div><b>${esc(d.ticker)}</b><small>${formatDate(d.data_publicacao)}</small></div><div><strong>${esc(d.tipo)}</strong><small>${esc(d.assunto||'Sem assunto informado')}</small><small class="doc-status ${pendente||revisao?'pending':'saved'}">${esc(d.status)}</small></div><div>${documentLinks(d)}${action}${classify}</div></article>`}).join('')||'<p class="empty">Nenhum documento foi encontrado com este filtro.</p>'}
async function loadDocumentNotifications(){
  const target=$('#document-notifications-list'), badge=$('#document-notifications-count');
  if(!target||!badge)return;
  try{
    const data=await api('/api/admin/document-notifications');
    const notices=data.notifications||[];
    badge.textContent=`${data.new_documents_total||0} novos`;
    badge.className='status '+((data.new_documents_total||0)>0?'ok':'neutral');
    target.innerHTML=notices.map(n=>{
      const docs=n.documents||[], sample=docs.slice(0,5);
      const lines=sample.map(d=>`<li><b>${esc(d.ticker)}</b> — ${esc(d.tipo)} <small>${formatDate(d.data)}</small></li>`).join('');
      const more=docs.length>sample.length?`<p class="help">+${docs.length-sample.length} documento(s) no detalhamento do Histórico.</p>`:'';
      return `<details class="document-notice"><summary><span><b>${esc(n.type)}</b><small>${formatDateTime(n.finished_at||n.started_at)}</small></span><strong>${n.new_documents||0} novo(s)</strong></summary><p>${esc(n.message||'Execução registrada.')}</p>${docs.length?`<ul>${lines}</ul>${more}`:'<p class="help">Nenhum documento novo nesta execução.</p>'}</details>`;
    }).join('')||'<p class="empty">Nenhuma coleta documental registrada ainda.</p>';
  }catch(e){
    badge.textContent='Indisponível';badge.className='status error';
    target.innerHTML=`<p class="empty">${esc(e.message)}</p>`;
  }
}
async function loadDocuments(ticker=''){if(!state.api||!state.token){view('configuracoes');return}$('#documents-count').textContent='Consultando';$('#documents-count').className='status neutral';try{const q=$('#document-search').value.trim(),status=$('#document-status').value;const params=new URLSearchParams();if(ticker)params.set('ticker',ticker);if(q)params.set('q',q);if(status)params.set('status',status);const [data]=await Promise.all([api('/api/admin/documents?'+params.toString()),loadDocumentNotifications()]);renderDocuments(data,ticker?`Documentos de ${ticker}`:'Documentos recentes');view('documentos')}catch(e){$('#documents-count').textContent='Falha na API';$('#documents-count').className='status error';$('#documents-list').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
// Veredito de saúde (11/12/2026): tudo bem = discreto; problema =
// destaque com o quê e desde quando. Erro de consulta nunca vira ok.
function renderSaude(data){
  const nivel=data.nivel||'atencao';
  const painel=$('#saude-veredito'),badge=$('#saude-nivel'),corpo=$('#saude-corpo');
  painel.className='panel saude saude-'+nivel;
  $('#saude-titulo').textContent=data.titulo||'O robô está bem?';
  badge.textContent=nivel==='ok'?'✓ Tudo bem':nivel==='problema'?'✕ Problema':'⚠ Atenção';
  badge.className='status '+(nivel==='ok'?'ok':nivel==='problema'?'error':'pending');
  const sinais=data.sinais||{},docs=sinais.documentos||{},exec=sinais.execucoes||{},snap=sinais.snapshots||{},serv=sinais.servicos||{};
  const linha=(rotulo,valor)=>valor?`<div><span>${rotulo}</span><b>${valor}</b></div>`:'';
  const servico=(rotulo,st)=>{const texto=st==='ok'?'Conectado':st==='error'?'Indisponível':st==='missing'?'Token ausente':st==='checking'?'Verificando':'Não verificado';const cls=st==='ok'?'ok':st==='error'||st==='missing'?'error':'neutral';return `<div><span>${rotulo}</span><b class="${cls}">${texto}</b></div>`};
  const motivos=(data.motivos||[]).map(m=>`<p class="saude-motivo">⚠ ${esc(m)}</p>`).join('');
  const ultima=exec.ultima?`${esc(exec.ultima.tipo)} · ${esc(exec.ultima.status)} · ${formatDateTime(exec.ultima.quando)}`:'';
  const detalhes=[
    linha('Última execução registrada',ultima),
    linha('Documentos',docs.erro?esc(docs.erro):`${docs.pendentes??'—'} pendente(s) · ${docs.erros??'—'} em erro · última movimentação ${formatDateTime(docs.ultimo_movimento)}`),
    linha('Fechamento ações',snap.acoes?`referência ${formatDate(snap.acoes.referencia)}`:(sinais.snapshot_acoes?.erro?esc(sinais.snapshot_acoes.erro):'')),
    linha('Fechamento FIIs',snap.fiis?`referência ${formatDate(snap.fiis.referencia)}`:(sinais.snapshot_fiis?.erro?esc(sinais.snapshot_fiis.erro):'')),
    linha('Tarefas rodando agora',exec.erro?esc(exec.erro):String(exec.em_andamento??'—')),
  ].join('');
  corpo.innerHTML=`${motivos}<div class="health saude-sinais">${detalhes}</div><div class="health saude-servicos">${servico('Render',serv.render)}${servico('Neon',serv.neon)}${servico('Google Drive',serv.drive)}${servico('GitHub Actions',serv.github)}</div><p class="help">${esc(data.agenda_nota||'')}</p>`;
}
async function loadSaude(){
  if(!state.api||!state.token)return;
  try{renderSaude(await api('/api/admin/saude'))}
  catch(e){
    const painel=$('#saude-veredito');if(painel)painel.className='panel saude saude-atencao';
    const badge=$('#saude-nivel');if(badge){badge.textContent='⚠ Não verificado';badge.className='status pending'}
    const corpo=$('#saude-corpo');if(corpo)corpo.innerHTML=`<p class="saude-motivo">⚠ Não consegui consultar a saúde do robô agora (${esc(e.message)}). Isso não é “tudo bem”.</p>`;
  }
}
function formatDateTime(value){if(!value)return '—';const d=new Date(value);return Number.isNaN(d)?esc(value):d.toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'})}
async function loadCoverage(){if(!state.api||!state.token)return;try{const[operations,cobertura]=await Promise.all([api('/api/admin/operations'),api('/api/admin/cobertura')]);renderOperations(operations);renderCobertura(cobertura)}catch(e){const el=$('#coverage-summary');if(el)el.innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
// Cobertura de conjunto (11/12/2026): na lógica dele — o que está
// completo não polui (linha discreta), lacuna aparece com os tickers.
function renderCobertura(data){
  const classes=data.classes||[];
  const lacunas=classes.reduce((soma,c)=>soma+(c.dimensoes||[]).filter(d=>!d.erro&&(d.faltam||[]).length).length,0);
  const badge=$('#coverage-updated');
  badge.textContent=lacunas?`${lacunas} lacuna(s)`:'Tudo coberto';
  badge.className='status '+(lacunas?'neutral':'ok');
  $('#coverage-summary').innerHTML=classes.map(c=>{
    const dims=(c.dimensoes||[]).map(d=>{
      if(d.erro)return `<p class="cobertura-erro">⚠ ${esc(d.rotulo)}: ${esc(d.erro)}</p>`;
      const pct=d.total?Math.round(100*d.cobertos/d.total):100;
      if(!(d.faltam||[]).length)return `<p class="cobertura-ok">✓ ${esc(d.rotulo)} — ${d.cobertos}/${d.total} (100%)</p>`;
      return `<details class="fold cobertura-lacuna"><summary><span><strong>${esc(d.rotulo)}</strong> — ${d.cobertos}/${d.total} (${pct}%) · faltam ${d.faltam.length}</span><span class="fold-hint">ver tickers</span></summary><div class="fold-body"><p class="cobertura-tickers">${d.faltam.map(t=>`<span>${esc(t)}</span>`).join('')}</p></div></details>`;
    }).join('');
    return `<section class="cobertura-classe"><h4>${esc(c.rotulo)} <span class="status neutral">${c.total} ativos</span></h4>${dims}</section>`;
  }).join('')||'<p class="empty">Nenhuma classe acompanhada.</p>';
}
function renderOperations(data){const c=data.coverage||{};const runs=data.workflow_runs||[];$('#workflow-runs').innerHTML=runs.map(r=>{const s=r.conclusion==='success'?'ok':r.conclusion==='failure'?'error':'neutral';const label=r.conclusion==='success'?'Concluída':r.conclusion==='failure'?'Falhou':r.status==='in_progress'?'Em andamento':'Pendente';return `<div class="health"><div><span>${esc(r.workflow)}</span><b class="${s}">${label}</b></div><small>${esc(r.title)} · ${formatDateTime(r.updated_at||r.started_at)}</small>${r.url?`<a class="document-link" href="${esc(r.url)}" target="_blank" rel="noopener">Ver execução ↗</a>`:''}</div>`}).join('')||(data.github_error?`<p class="empty">${esc(data.github_error)}</p>`:'<p class="empty">Nenhuma varredura encontrada.</p>')}
function historyStatus(s){return s==='CONCLUIDA'||s==='ENVIADA'?'ok':s==='FALHOU'?'error':'neutral'}
async function loadHistory(){if(!state.api||!state.token){view('configuracoes');return}try{const data=await api('/api/admin/history');const ops=data.operations||[],notes=data.notifications||[];state.historyOps=Object.fromEntries(ops.map(x=>[x.id,x]));$('#history-operations').innerHTML=ops.map(x=>`<div class="health"><div><span>${esc(x.type)}${x.ticker?' · '+esc(x.ticker):''}</span><b class="${historyStatus(x.status)}">${esc(x.status)}</b></div><small>${esc(x.message||x.error||'Sem detalhe')} · ${formatDateTime(x.finished_at||x.started_at)}</small><button class="document-link" data-show-progress="${x.id}">Ver progresso</button></div>`).join('')||'<p class="empty">Ainda não há operações persistidas.</p>';$('#history-notifications').innerHTML=notes.map(x=>`<div class="health"><div><span>${esc(x.type)}${x.ticker?' · '+esc(x.ticker):''}</span><b class="${historyStatus(x.status)}">${esc(x.status)}</b></div><small>${esc(x.summary||x.error||'Sem detalhe')} · ${formatDateTime(x.sent_at||x.created_at)}</small></div>`).join('')||'<p class="empty">Nenhuma notificação registrada desde a ativação do histórico.</p>'}catch(e){const msg=`<p class="empty">${esc(e.message)}</p>`;$('#history-operations').innerHTML=msg;$('#history-notifications').innerHTML=msg}}
function showProgress(id){
  const op=state.historyOps?.[id]||{},details=op.details||{},result=details.resultado||{};
  const lines=details.progress||[];
  const docGroup=(titulo,grupo)=>{
    const itens=grupo?.itens||[];
    const resumo=grupo?`<p class="help">Fila: ${grupo.fila??'—'} · selecionados: ${grupo.lote??'—'} · processados: ${grupo.processados??0} · Drive: ${grupo.salvo_drive??0} · revisão: ${grupo.revisao??0} · erros: ${grupo.erros??0}</p>`:'';
    const rows=itens.map(item=>`<div class="detail-doc"><div><b>${esc(item.ticker)} · ${esc(item.tipo)}</b><small>${esc(item.classe||titulo)} · ${esc(item.status||'PROCESSADO')}</small></div></div>`).join('');
    return `<section class="panel"><p class="eyebrow">${titulo}</p>${resumo}${rows||'<p class="empty">Nenhum documento processado neste lote.</p>'}</section>`;
  };
  const documental=result.fii||result.acoes;
  const acoes=result.acoes?.tentados||details.acoes_selecionadas||[];
  const fiis=result.fiis?.tentados||details.fiis_selecionados||[];
  const falhas=[...(result.acoes?.falhas||[]),...(result.fiis?.falhas||[])];
  const lista=(titulo,itens)=>`<section class="panel"><p class="eyebrow">${titulo}</p>${itens.length?`<p>${itens.map(esc).join(' · ')}</p>`:'<p class="empty">Nenhum ativo registrado.</p>'}</section>`;
  const relatorio=documental?`<section class="panel"><p class="eyebrow">NOTIFICAÇÃO DO LOTE</p><h3>Processamento documental</h3><p class="help">Telegram: ${details.telegram_resumo_enviado?'resumo enviado':'resumo não enviado ou administrador não configurado'}.</p></section>${docGroup('FIIs',result.fii)}${docGroup('AÇÕES',result.acoes)}`:`${lista('AÇÕES PROCESSADAS',acoes)}${lista('FIIs PROCESSADOS',fiis)}${falhas.length?lista('FALHAS',falhas):''}`;
  $('#asset-detail-content').innerHTML=`<p class="eyebrow">RESULTADO DA OPERAÇÃO</p><h2>${esc(op.type||'Tarefa')}</h2><p class="help">${esc(op.ticker||'Lote automático')} · ${esc(op.status||'—')}</p><section class="panel"><p class="eyebrow">ETAPAS</p>${lines.map(x=>`<div class="detail-doc"><span>${esc(x.message)}</span><small>${formatDateTime(x.at)}</small></div>`).join('')||'<p class="empty">O resultado foi registrado sem etapas intermediárias.</p>'}</section>${relatorio}`;
  $('#asset-dialog').showModal();
}
async function loadAlerts(){if(!state.api||!state.token){view('configuracoes');return}try{const data=await api('/api/admin/alerts');const rows=data.alerts||[];$('#alerts-list').innerHTML=rows.map(x=>`<div class="health"><div><span>${esc(x.ticker)} · ${esc(x.indicator)}</span><b class="${x.sent?'ok':'neutral'}">${x.sent?'Telegram enviado':'Evento sem envio'}</b></div><small>${esc(x.reason)}${x.variation!==null?` · ${esc(x.variation)}%`:''} · ${formatDateTime(x.at)}</small></div>`).join('')||'<p class="empty">Nenhum evento de alerta persistido foi encontrado. Isso não significa “zero no mercado”; significa que nenhum evento passou pelas regras e foi gravado.</p>'}catch(e){$('#alerts-list').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
function marketNumber(v,code){if(v===null||v===undefined)return '—';const n=Number(v);if(!Number.isFinite(n))return esc(v);if(code==='USD_BRL_PTAX')return 'R$ '+n.toLocaleString('pt-BR',{minimumFractionDigits:4,maximumFractionDigits:4});return n.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:4})+(code==='IPCA'||code==='CDI'||code.includes('SELIC')?'%':'')}
async function loadMarket(){if(!state.api||!state.token){view('configuracoes');return}try{const data=await api('/api/admin/market'),series=data.series||[],history=data.history||[],treasury=data.treasury||[];$('#market-summary').innerHTML=series.map(s=>`<article><small>${esc(s.nome)}</small><strong>${marketNumber(s.valor,s.codigo)}</strong><p>${s.referencia_em?formatDate(s.referencia_em):'Sem referência'} · ${esc(s.fonte)}</p></article>`).join('')||'<p class="empty">Nenhuma série foi coletada ainda.</p>';const grouped={};history.forEach(h=>{(grouped[h.codigo]??=[]).push(h)});$('#market-history').innerHTML=Object.entries(grouped).map(([code,rows])=>{const first=Number(rows[0]?.valor),last=Number(rows.at(-1)?.valor),delta=Number.isFinite(first)&&Number.isFinite(last)?last-first:null;return `<div class="health"><div><span>${esc(code)}</span><b class="${delta===null?'neutral':delta>=0?'ok':'error'}">${delta===null?'—':(delta>=0?'+':'')+delta.toFixed(4)}</b></div><small>${rows.length} referências · última: ${formatDate(rows.at(-1)?.referencia_em)}</small></div>`}).join('')||'<p class="empty">Sem histórico suficiente ainda.</p>';$('#treasury-list').innerHTML=treasury.map(t=>`<div class="health"><div><span>${esc(t.nome_titulo)} ${t.vencimento?formatDate(t.vencimento):''}</span><b class="ok">${t.taxa_compra!==null?Number(t.taxa_compra).toFixed(3)+'% a.a.':'—'}</b></div><small>Compra: ${t.preco_compra!==null?'R$ '+Number(t.preco_compra).toLocaleString('pt-BR',{minimumFractionDigits:2}):'—'} · ref. ${formatDate(t.referencia_em)}</small></div>`).join('')||'<p class="empty">O coletor diário ainda não gravou títulos.</p>'}catch(e){const msg=`<p class="empty">${esc(e.message)}</p>`;$('#market-summary').innerHTML=msg;$('#market-history').innerHTML=msg;$('#treasury-list').innerHTML=msg}}
function money(v){const n=Number(v);return v===null||v===undefined||!Number.isFinite(n)?'—':'R$ '+n.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})}
function percent(v,digits=2){const n=Number(v);return Number.isFinite(n)?`${n.toLocaleString('pt-BR',{minimumFractionDigits:digits,maximumFractionDigits:digits})}%`:'—'}
function compactNumber(v){const n=Number(v);if(!Number.isFinite(n))return '—';return new Intl.NumberFormat('pt-BR',{notation:'compact',maximumFractionDigits:1}).format(n)}
function instrumentRow(x){const variation=Number(x.variacao_percentual);const variationText=Number.isFinite(variation)?`${variation>=0?'+':''}${percent(variation)}`:'Sem variação';return `<button class="asset-row" data-instrument="${esc(x.ticker)}"><div class="asset-row-title"><b>${esc(x.ticker)} <span class="status neutral">${esc(x.tipo)}</span></b><small>${esc(x.nome||'Nome ainda não recebido')}</small><small class="asset-index">${esc(x.indice_referencia||x.simbolo_exterior||'Índice não informado')}</small></div><div class="asset-row-price"><b>${money(x.fechamento)}</b><small class="${Number.isFinite(variation)&&variation>=0?'ok':'error'}">${variationText}</small></div></button>`}
function instrumentOpportunityRow(x){return `<article class="asset-chip"><b>${esc(x.ticker)} <span class="status neutral">${esc(x.tipo)}</span></b><small>${esc(x.nome||'')}</small><small>${esc((x.motivos||[]).join(' · '))}</small><small>Triagem: ${Number(x.score||0).toFixed(2)} · ref. ${formatDate(x.referencia_em)}</small></article>`}
function stockOpportunityRow(item){const motivos=item.motivos&&typeof item.motivos==='object'?item.motivos:{};const criterios=item.criterios&&typeof item.criterios==='object'?item.criterios:{};const detalhe=Object.entries(motivos).map(([k,v])=>{const c=criterios[k]||{};const valor=typeof v==='object'?JSON.stringify(v):String(v);return '<span class="status neutral">'+esc(k)+': '+esc(valor)+(c.min!==undefined?' · mín '+esc(c.min):'')+(c.max!==undefined?' · máx '+esc(c.max):'')+'</span>'}).join(' ');return '<article class="panel"><div class="panel-title"><div><h3>'+esc(item.ticker)+'</h3><p class="help">'+esc(item.classe||'ACAO')+' · referência '+esc(formatDate(item.referencia_em))+' · fonte '+esc(item.fonte||'—')+'</p></div><span class="status ok">Score '+esc(item.score??'—')+'</span></div><div class="chips">'+(detalhe||'<span class="status neutral">Critérios sem detalhamento</span>')+'</div></article>'}
async function loadStockOpportunities(){if(!state.api||!state.token){view('configuracoes');return}try{const results=await Promise.allSettled([api('/api/admin/opportunities/stocks?limit=200'),api('/api/admin/opportunities/instruments')]);const stock=results[0].status==='fulfilled'?results[0].value:{opportunities:[],criteria:{}};const instruments=results[1].status==='fulfilled'?results[1].value:{opportunities:[],criteria:''};const rows=stock.opportunities||[],instrumentRows=instruments.opportunities||[],criteria=stock.criteria||{};$('#stock-opportunities-count').textContent=(rows.length+instrumentRows.length)+' elegíveis';$('#stock-opportunities-criteria').innerHTML='<b>Critérios registrados</b><p>'+esc(criteria.description||'')+'</p><p class="help">Ações: '+esc((criteria.fields||[]).join(', '))+' · instrumentos: '+esc(instruments.criteria||'')+'</p>';const cards=[rows.map(stockOpportunityRow).join(''),instrumentRows.map(instrumentOpportunityRow).join('')].join('');$('#stock-opportunities-list').innerHTML=cards||'<p class="empty">Nenhuma oportunidade elegível na última triagem.</p>'}catch(e){$('#stock-opportunities-list').innerHTML='<p class="empty">'+esc(e.message)+'</p>'}}
async function loadInstrumentOpportunities(){if(!['ETF','BDR'].includes(assetCategory)){return}try{const data=await api('/api/admin/opportunities/instruments');const rows=data.opportunities||[];$('#assets-count').textContent=`${rows.length} candidato(s)`;$('#assets-list').innerHTML=`<div class="doc-guide"><b>Triagem de oportunidades</b><p>${esc(data.criteria||'')}</p></div>`+(rows.map(instrumentOpportunityRow).join('')||'<p class="empty">Nenhum candidato ainda. O robô exige preço recente, liquidez mínima e histórico suficiente; isso não é um julgamento de qualidade do ativo.</p>')}catch(e){$('#assets-list').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
function instrumentMetric(m){const labels={distancia_maxima_1a:'Distância da máxima (12 meses)',max_drawdown_1a:'Maior queda no período (12 meses)',retorno_periodo_coletado:'Retorno no período coletado',volatilidade_30d:'Volatilidade anualizada (30 dias)',liquidez_media_30d_brl:'Liquidez média diária (30 dias)',volume_medio_30d:'Volume médio diário (30 dias)'};const key=String(m.chave||'');const value=Number(m.valor_numerico);let shown=m.valor_texto||'—';if(Number.isFinite(value)){if(key==='liquidez_media_30d_brl')shown=`R$ ${compactNumber(value)}/dia`;else if(key==='volume_medio_30d')shown=`${compactNumber(value)} cotas/dia`;else if(String(m.unidade||'').includes('%'))shown=percent(value);else shown=value.toLocaleString('pt-BR',{maximumFractionDigits:2})+(m.unidade?` ${m.unidade}`:'')}const source=String(m.fonte||'').replaceAll('_',' ').toLowerCase();return `<div class="data-field"><span>${esc(labels[key]||key.replaceAll('_',' '))}<small>${source?`Base: ${esc(source)}`:''}</small></span><b>${esc(shown)}</b></div>`}
async function openInstrument(ticker){try{const d=await api('/api/admin/instruments/'+encodeURIComponent(ticker));const i=d.instrument||{},metrics=d.metrics||[],history=d.history||[];const rows=metrics.map(instrumentMetric).join('')||'<p class="empty">Ainda não há indicadores. Atualize a ficha para coletar o primeiro histórico.</p>';const h=history.slice(0,7).map(x=>`<div class="data-field"><span>${formatDate(x.referencia_em)}<small>${esc(String(x.fonte||'fonte não informada').replaceAll('_',' ').toLowerCase())}</small></span><b>${money(x.fechamento)} ${x.variacao_percentual!==null&&x.variacao_percentual!==undefined?`(${percent(x.variacao_percentual)})`:''}</b></div>`).join('')||'<p class="empty">Sem histórico diário ainda.</p>';$('#asset-detail-content').innerHTML=`<p class="eyebrow">FICHA DE ${esc(i.tipo||'ATIVO')}</p><h2>${esc(i.ticker)} <span class="status neutral">${esc(i.tipo)}</span></h2><p class="help">${esc(i.nome||'Nome não informado')} · índice de referência: ${esc(i.indice_referencia||'não informado')}. Indicadores calculados servem para comparação e não são dados oficiais do emissor.</p><div class="asset-detail-actions"><button class="primary" data-update-instrument="${esc(i.ticker)}">Atualizar dados</button></div><section class="panel"><p class="eyebrow">INDICADORES DE ACOMPANHAMENTO</p><h3>Liquidez, risco e desempenho</h3>${rows}</section><section class="panel"><p class="eyebrow">HISTÓRICO DIÁRIO</p><h3>Últimos fechamentos</h3>${h}</section>`;$('#asset-dialog').showModal()}catch(e){alert(e.message)}}
async function loadSources(){if(!state.api||!state.token){view('configuracoes');return}try{const data=await api('/api/admin/sources');const labels={ok:'Conectada',configured:'Configurada',missing:'Chave ausente',checking:'Verificando',error:'Indisponível',unknown:'Não testada'};const rows=data.sources||[];$('#sources-grid').innerHTML=rows.map(x=>{const cls=x.status==='ok'||x.status==='configured'?'ok':x.status==='error'||x.status==='missing'?'error':'neutral';return `<article class="panel"><h3>${esc(x.name)}</h3><p>${esc(x.detail)}</p><b class="${cls}">${labels[x.status]||'Não verificada'}</b></article>`}).join('')}catch(e){$('#sources-grid').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
function bytes(n){let v=Number(n)||0;if(v<1024)return `${v} B`;const units=['KB','MB','GB','TB'];let i=-1;do{v/=1024;i++}while(v>=1024&&i<units.length-1);return `${v.toFixed(v>=10?0:1)} ${units[i]}`}
let storagePolling=false;async function loadStorage(force=false){if(!state.api||!state.token){view('configuracoes');return}try{const data=await api('/api/admin/storage'+(force?'?refresh=1':'')),d=data.drive||{},n=data.neon||{};if(data.status==='error')throw new Error(`Medição indisponível: ${data.error||'erro desconhecido'}`);const working=data.status==='measuring'||data.status==='not_measured',partial=data.status==='partial';$('#storage-status').innerHTML=`<div class="panel-title"><div><h3>${working?'Medição em andamento':partial?'Medição parcial':'Medição concluída'}</h3><p class="help">${esc(data.phase||'Preparando medição…')}</p></div><span class="status ${working||partial?'neutral':'ok'}">${working?'Contando':partial?'Parcial':'Dados reais'}</span></div>`;$('#storage-grid').innerHTML=`<article><span>▣</span><small>Neon — banco completo</small><strong>${n.database_bytes!==undefined?bytes(n.database_bytes):'…'}</strong><p>Tabelas e índices da base do robô</p></article><article><span>▤</span><small>Google Drive — robô</small><strong>${d.robo_bytes!==undefined?bytes(d.robo_bytes):'Contando…'}</strong><p>${d.arquivos??'—'} arquivos · ${d.pdfs??'—'} PDFs${partial?` · ${d.pastas_pendentes||0} pasta(s) ainda não medidas`:''}</p></article><article><span>◌</span><small>Google — conta inteira</small><strong>${d.conta_usada_bytes!==undefined?bytes(d.conta_usada_bytes):'…'}</strong><p>de ${d.conta_limite_bytes?bytes(d.conta_limite_bytes):'cota não informada'}</p></article><article><span>▦</span><small>Estrutura do Drive</small><strong>${d.pastas??'—'}</strong><p>pastas do robô</p></article>`;if(working&&!storagePolling){storagePolling=true;setTimeout(()=>{storagePolling=false;loadStorage(false)},5000)}}catch(e){$('#storage-status').innerHTML=`<p class="empty">${esc(e.message)}</p>`}}
function renderMainMarket(data){const wanted=['SELIC_META','SELIC_EFETIVA','CDI','USD_BRL_PTAX'];const labels={SELIC_META:'Meta Selic',SELIC_EFETIVA:'Selic efetiva diária',CDI:'CDI diário',USD_BRL_PTAX:'Dólar PTAX'};const macros=(data.series||[]).filter(s=>wanted.includes(s.codigo)).map(s=>`<article><small>${labels[s.codigo]||esc(s.nome)}</small><strong>${marketNumber(s.valor,s.codigo)}</strong><p>Referência: ${formatDate(s.referencia_em)} · ${esc(s.fonte||'')}</p></article>`);const indices=(data.indices||[]).map(i=>{const variacao=i.variacao_percentual===null||i.variacao_percentual===undefined?'Variação não informada':`${Number(i.variacao_percentual)>=0?'+':''}${Number(i.variacao_percentual).toFixed(2)}%`;return `<article><small>${esc(i.indice)} · fechamento</small><strong>${Number(i.fechamento||0).toLocaleString('pt-BR',{maximumFractionDigits:2})}</strong><p class="${Number(i.variacao_percentual)>=0?'ok':'error'}">${variacao} · pregão ${formatDate(i.data_pregao)}</p></article>`});$('#main-market').innerHTML=[...indices,...macros].join('')||'<p class="empty">Ainda não há referências de mercado disponíveis.</p>'}
function precisaLeiturasIa(doc){
  const dados=doc.leituras_ia;if(!dados||!(dados.leituras||[]).length)return '';
  const oficial=String(doc.tipo||'').trim().toLowerCase();
  const divergente=dados.leituras.some(l=>Number(l.confianca)>0&&String(l.tipo||'').trim().toLowerCase()!==oficial);
  const leituras=dados.leituras.map((l,i)=>{
    const conf=l.confianca===null||l.confianca===undefined?'':Number(l.confianca)===0?' (0% — não opinou)':` (${esc(l.confianca)}%)`;
    return `<span>${i+1}ª leitura da IA: <strong>${esc(l.tipo)}</strong>${conf}</span>`;
  }).join('');
  const aviso=divergente?'<span class="precisa-divergencia">⚠ A IA leu um tipo diferente do oficial — confira antes de decidir.</span>':'';
  return `<div class="precisa-ia">${aviso}${leituras}</div>`;
}
function precisaAssuntoHumano(doc){
  // Backend novo manda assunto_exibicao limpo; o fallback limpa o
  // metadado interno (ex.: BACKFILL_GERENCIAL_ENTREGA:...) no cliente.
  if(doc.assunto_exibicao!==undefined&&doc.assunto_exibicao!==null)return String(doc.assunto_exibicao).trim();
  return String(doc.assunto||'').split(';').map(t=>t.replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?::[^\s;]+)?\b/g,'').replace(/\b\d{4}-\d{2}-\d{2}\b/g,'').replace(/\s+/g,' ').trim()).filter(Boolean).join('; ');
}
function precisaLinksDocumento(doc){
  // Links para analisar antes de decidir: origem oficial e Drive são
  // distintos; documento em revisão pode ainda não ter cópia no Drive.
  const links=doc.links||{};
  let origemUrl=links.origem_url||'',origemRotulo=links.origem_rotulo||'',driveUrl=links.drive_url||'';
  if(!origemUrl&&!driveUrl){ // backend antigo: deriva dos campos legados
    if(doc.url&&String(doc.url).includes('drive.google.com'))driveUrl=doc.url;
    else if(doc.origin_url){origemUrl=doc.origin_url;origemRotulo=`Abrir origem ${doc.origin||'oficial'}`}
  }
  const seguro=u=>/^https?:\/\//i.test(String(u||''))?String(u):'';
  origemUrl=seguro(origemUrl);driveUrl=seguro(driveUrl);
  const botoes=[
    origemUrl?`<a class="precisa-link" href="${esc(origemUrl)}" target="_blank" rel="noopener">${esc(origemRotulo||'Abrir documento na fonte')} ↗</a>`:'',
    driveUrl?`<a class="precisa-link" href="${esc(driveUrl)}" target="_blank" rel="noopener">Abrir no Drive ↗</a>`:'',
  ].filter(Boolean).join('');
  if(botoes)return `<div class="precisa-links">${botoes}${driveUrl?'':'<span class="precisa-sem-drive">Ainda sem cópia no Drive</span>'}</div>`;
  return '<div class="precisa-links"><span class="precisa-sem-drive">Sem link registrado para analisar</span></div>';
}
function precisaContextoClassificacao(item){
  const c=item.contexto||{};const partes=[];
  if(c.nome&&String(c.nome).toUpperCase()!==item.ticker)partes.push(esc(c.nome));
  if(c.tipo_atual||c.segmento_atual)partes.push(`hoje: ${esc(c.tipo_atual||'N/D')} / ${esc(c.segmento_atual||'N/D')}`);
  else if(c.fora_da_planilha)partes.push('fora da BD_FIIs');
  if(c.segmento_fonte&&c.segmento_fonte!==c.segmento_atual)partes.push(`segmento na fonte: ${esc(c.segmento_fonte)}`);
  const sug=c.sugestao_catalogo||{};
  if(sug.tipo)partes.push(`catálogo sugere ${esc(sug.tipo)} / ${esc(sug.segmento||'N/D')} (não aplicado)`);
  const comp=c.composicao||{},pct=comp.percentuais||{};
  if(Object.keys(pct).length){
    const fmt=v=>`${Math.round(Number(v||0)*100)}%`;
    partes.push(`composição CVM (${esc(comp.referencia||'sem data')}): imóveis/SPE ${fmt(pct.imoveis_spe)}, papel ${fmt(pct.papel)}, cotas ${fmt(pct.cotas_fii)}`);
  }else if(c.composicao_indisponivel)partes.push('composição CVM indisponível');
  return partes.length?`<small>${partes.join(' · ')}</small>`:'';
}
function precisaFavoritos(cadastro){
  const fav=cadastro.favorites||{};
  const fiis=(fav.fii||[]).join(', '),acoes=(fav.acao||[]).join(', ');
  if(!fiis&&!acoes)return '<small>Sem favoritos escolhidos</small>';
  return `<small>Favoritos: ${[fiis?`FIIs ${esc(fiis)}`:'',acoes?`Ações ${esc(acoes)}`:''].filter(Boolean).join(' · ')}</small>`;
}
function renderPendencias(data){
  const box=$('#precisa-list'),count=$('#precisa-count'),panel=$('#precisa-de-voce');
  if(!box||!count)return;
  const documentos=data.documentos||[],classificacoes=data.classificacoes||[],cadastros=data.cadastros||[],erros=data.erros||{};
  const total=data.total??(documentos.length+classificacoes.length+cadastros.length);
  // Lógica do dono: fila sem pendência não aparece. Só renderiza o
  // cartão de quem tem item — ou erro, que nunca se esconde como zero.
  const filas=[
    {nome:'documentos',titulo:'Documentos em revisão',itens:documentos},
    {nome:'classificacoes',titulo:'Classificação de FII',itens:classificacoes},
    {nome:'cadastros',titulo:'Cadastros aguardando',itens:cadastros},
  ].filter(fila=>fila.itens.length>0||erros[fila.nome]);
  panel?.classList.toggle('precisa-vazio',filas.length===0);
  if(panel)panel.dataset.filas=String(filas.length);
  if(filas.length===0){
    count.textContent='Nada pendente';count.className='status ok';
    box.innerHTML='<p class="precisa-nada">✓ Nada esperando você</p>';
    return;
  }
  count.textContent=total===1?'1 decisão':total?`${total} decisões`:'Erro ao consultar';
  count.className='status '+(total?'pending':'error');
  const erroFila=nome=>erros[nome]?`<p class="empty">⚠ ${esc(erros[nome])}</p>`:'';
  const opcoes=[['papel','Papel'],['tijolo','Tijolo'],['hibrido','Híbrido'],['fof','FOF']];
  const itemDocumento=d=>{const assunto=precisaAssuntoHumano(d);return `
      <div class="precisa-item precisa-doc"><div class="precisa-doc-top"><b class="precisa-ticker">${esc(d.ticker)}</b>${d.data_publicacao?`<span class="precisa-data">Referência ${formatDate(d.data_publicacao)}</span>`:''}</div><p class="precisa-tipo"><span>Tipo oficial</span><strong>${esc(d.tipo||'Não classificado')}</strong></p>${assunto?`<p class="precisa-assunto">${esc(assunto)}</p>`:''}${precisaLeiturasIa(d)}${precisaLinksDocumento(d)}
      <div class="precisa-actions"><button class="document-link" data-edit-document="${d.id}" data-current-type="${esc(d.tipo)}" data-asset-type="${esc(d.asset_type)}" data-ticker="${esc(d.ticker)}">Classificar</button><button class="document-link" data-process-document="${d.id}">Salvar no Drive</button></div></div>`};
  const itemClassificacao=item=>`
      <div class="precisa-item"><div><b class="precisa-ticker">${esc(item.ticker)}</b>${precisaContextoClassificacao(item)}</div>
      <div class="precisa-actions">${opcoes.map(([codigo,rotulo])=>`<button class="document-link" data-precisa-classificacao="${item.id}" data-opcao="${codigo}" data-ticker="${esc(item.ticker)}" data-rotulo="${rotulo}">${rotulo}</button>`).join('')}</div></div>`;
  const itemCadastro=c=>`
      <div class="precisa-item"><div><b class="precisa-ticker">${esc(c.name)}</b><small>${esc(c.email||'sem e-mail')}${c.created_at?` · ${formatDateTime(c.created_at)}`:''}</small>${precisaFavoritos(c)}</div>
      <div class="precisa-actions"><button class="document-link" data-precisa-cadastro="${c.id}" data-decisao="aprovar_cadastro" data-nome="${esc(c.name)}">Aprovar</button><button class="document-link" data-precisa-cadastro="${c.id}" data-decisao="rejeitar_cadastro" data-nome="${esc(c.name)}">Recusar</button></div></div>`;
  const renderItem={documentos:itemDocumento,classificacoes:itemClassificacao,cadastros:itemCadastro};
  const cartoes=filas.map(fila=>`
    <article class="precisa-card precisa-card-${fila.nome}"><h4>${fila.titulo} <span>${fila.itens.length}</span></h4>${erroFila(fila.nome)}${fila.itens.length?`<div class="precisa-itens">${fila.itens.map(renderItem[fila.nome]).join('')}</div>`:''}</article>`).join('');
  box.innerHTML=`
  <div class="precisa-grid precisa-grid-${filas.length}">${cartoes}
  </div>`;
}
async function loadPendencias(){
  const box=$('#precisa-list'),count=$('#precisa-count');
  if(!box||!count)return;
  if(!state.api||!state.token){
    $('#precisa-de-voce')?.classList.remove('precisa-vazio');
    count.textContent='Sem conexão';count.className='status neutral';
    box.innerHTML='<p class="empty">Conecte a API para ver documentos em revisão, classificações de FII e cadastros aguardando sua decisão.</p>';
    return;
  }
  try{
    renderPendencias(await api('/api/admin/pendencias'));
  }catch(e){
    $('#precisa-de-voce')?.classList.remove('precisa-vazio');
    count.textContent='Indisponível';count.className='status error';
    box.innerHTML=`<p class="empty">⚠ Não foi possível consultar as pendências agora: ${esc(e.message)}</p>`;
  }
}
document.addEventListener('click',async e=>{
  const classif=e.target.closest('[data-precisa-classificacao]');
  const cadastro=e.target.closest('[data-precisa-cadastro]');
  const button=classif||cadastro;
  if(!button)return;
  e.preventDefault();
  const payload=classif
    ?{action:'responder_classificacao_fii',pergunta_id:Number(classif.dataset.precisaClassificacao),opcao:classif.dataset.opcao}
    :{action:cadastro.dataset.decisao,usuario_id:Number(cadastro.dataset.precisaCadastro)};
  const pergunta=classif
    ?`Classificar ${classif.dataset.ticker} como ${classif.dataset.rotulo}? A escolha fica bloqueada contra sobrescrita automática.`
    :`${cadastro.dataset.decisao==='aprovar_cadastro'?'Aprovar':'Recusar'} o cadastro de ${cadastro.dataset.nome}?`;
  if(!confirm(pergunta))return;
  button.disabled=true;const rotuloOriginal=button.textContent;button.textContent='Gravando…';
  try{
    const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify(payload)});
    alert(result.message||'Decisão registrada.');
    loadPendencias();if(cadastro)loadUsersPanel();
  }catch(err){button.disabled=false;button.textContent=rotuloOriginal;alert(err.message)}
});
async function refresh(){loadPendencias();loadSaude();if(!state.api||!state.token){setConnection('neutral','Sem conexão');return}setConnection('neutral','Consultando');try{const[d,catalog,operations,market]=await Promise.all([api('/api/admin/status'),api('/api/admin/assets'),api('/api/admin/operations'),api('/api/admin/market')]);setConnection('ok','Conectado');$('#timeline').innerHTML=(d.recent||[]).map(x=>`<div class="health"><div><span>${esc(x.label)}</span><b class="${x.status==='ok'?'ok':x.status==='falha'?'error':'neutral'}">${esc(x.when)}</b></div></div>`).join('')||'<p class="empty">Ainda não há execuções registradas.</p>';renderMainMarket(market);renderAssets(catalog);renderOperations(operations)}catch(e){setConnection('error','Falha na API');console.warn(e)}}
async function openClassification(button){const id=button.dataset.editDocument,assetType=String(button.dataset.assetType||'FII').toUpperCase();const select=$('#classify-type');$('#classify-document-id').value=id;$('#classify-document-info').textContent=`${button.dataset.ticker||'Ativo'} · tipo atual: ${button.dataset.currentType||'Não classificado'}`;$('#classify-result').textContent='';select.innerHTML='<option value="">Carregando catálogo…</option>';$('#classify-dialog').showModal();try{const data=await api('/api/admin/document-types?asset_type='+encodeURIComponent(assetType));select.innerHTML='<option value="">Escolha o tipo</option>'+data.types.map(t=>`<option value="${esc(t)}" ${t===button.dataset.currentType?'selected':''}>${esc(t)}</option>`).join('')}catch(err){select.innerHTML='<option value="">Catálogo indisponível</option>';$('#classify-result').textContent='⚠ '+err.message}}
function renderAssets(catalog){const ativos=catalog.assets||[];const totals=catalog.totals||{};$('#assets-count').textContent=`${totals.assets??ativos.length} ativos`;$('#assets-count').className='status ok';$('#assets-list').innerHTML=ativos.map(a=>{const internacional=Boolean(a.instrumento_internacional);const action=internacional?'data-instrument':'data-asset';const detalhe=internacional?`Última cotação: ${a.ultima_cotacao_em?formatDate(a.ultima_cotacao_em):'—'}`:`Último doc: ${a.ultimo_documento_em?formatDateTime(a.ultimo_documento_em):'—'}`;return `<button class="asset-chip" ${action}="${esc(a.ticker)}"><b>${esc(a.ticker)}</b><small>${esc(a.tipo)}${internacional?' · sem fluxo documental':''}</small><small>${internacional?'Indicadores e cotação monitorados':`${a.documentos||0} docs · ${a.pendentes||0} pendentes · ${a.revisao||0} revisão`}</small><small>${detalhe}</small></button>`}).join('')||'<p class="empty">Nenhum ativo encontrado no Neon.</p>'}
document.addEventListener('click',e=>{const edit=e.target.closest('[data-edit-document]');if(!edit)return;e.preventDefault();e.stopImmediatePropagation();openClassification(edit)},true);
document.addEventListener('click',e=>{const pending=e.target.closest('[data-detail-process]');if(!pending)return;e.preventDefault();e.stopImmediatePropagation();if(confirm(`Processar somente os documentos pendentes de ${pending.dataset.detailProcess}?`))executeAssetAction('processar_pendentes_fii',pending.dataset.detailProcess)},true);
document.addEventListener('click',async e=>{const button=e.target.closest('[data-detail-fundamentals]');if(!button)return;e.preventDefault();e.stopImmediatePropagation();const ticker=button.dataset.detailFundamentals;if(!confirm(`Buscar cinco anos de fundamentos oficiais de ${ticker}? A execução será isolada no GitHub Actions.`))return;button.disabled=true;try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'coletar_fundamentos_valuation',ticker,period:'5'})});alert(result.message||'Coleta enviada.');$('#asset-dialog')?.close()}catch(err){alert(err.message);button.disabled=false}},true);
document.addEventListener('click',async e=>{const b=e.target.closest('[data-detail-classification]');if(!b)return;e.preventDefault();e.stopImmediatePropagation();const classe=prompt('Classe manual (ex.: Multi estratégia):',b.dataset.classe||'');if(classe===null)return;const segmento=prompt('Segmento manual (ex.: Multi categorias):',b.dataset.segmento||'');if(segmento===null)return;const estrategia=prompt('Estratégia, se desejar:',b.dataset.estrategia||'');if(estrategia===null)return;try{const r=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'salvar_classificacao_manual',ticker:b.dataset.detailClassification,classe,segmento,estrategia})});alert(r.message||'Classificação manual salva.');openAsset(b.dataset.detailClassification)}catch(err){alert(err.message)}},true);
function loadInstruments(){return loadAssets()}
document.addEventListener('click',e=>{const category=e.target.closest('[data-asset-category]');if(!category)return;assetCategory=category.dataset.assetCategory;$$('[data-asset-category]').forEach(x=>x.classList.toggle('active',x===category));loadAssets()});
const workflowFields=document.createElement('section');workflowFields.id='document-workflow-fields';workflowFields.className='document-workflow-fields hidden';workflowFields.innerHTML=`<fieldset><legend>O que deseja buscar?</legend><div class="document-class-grid"><label><input type="checkbox" data-document-class="ACAO" value="ACAO"> Ações</label><label><input type="checkbox" data-document-class="FII" value="FII"> Fundos imobiliários</label></div></fieldset><div id="document-workflow-types"><p class="empty">Os tipos aparecerão depois que a configuração for carregada.</p></div><label>Quantidade de dias<input id="document-workflow-days" type="number" min="1" max="365" step="1" value="30" required></label><p id="document-workflow-status" class="status neutral">Selecione as classes.</p>`;
$('#period-field').insertAdjacentElement('afterend',workflowFields);
const workflowStyle=document.createElement('style');workflowStyle.textContent='.document-workflow-fields{display:grid;gap:14px}.document-workflow-fields fieldset{border:1px solid var(--line);border-radius:9px;padding:13px;display:grid;gap:9px}.document-workflow-fields legend{color:var(--gold2);font-size:12px;padding:0 6px}.document-class-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.document-workflow-fields label{display:flex;grid-template-columns:none;align-items:center;gap:8px}.document-workflow-fields input[type="checkbox"]{width:auto}.document-workflow-fields input[type="number"]{width:100%}#document-workflow-types{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:620px){#document-workflow-types,.document-class-grid{grid-template-columns:1fr}}';document.head.appendChild(workflowStyle);
$$('[data-command="forcar_documentos"]').forEach(button=>{button.dataset.command='buscar_documentos_workflow';button.textContent='Buscar documentos'});

renderCommands();$('#api-url').value=state.api;$('#api-token').value=state.token;$('#remember-device').checked=Boolean(savedToken);
$$('.nav').forEach(x=>x.onclick=()=>openView(x.dataset.view));$$('[data-go]').forEach(x=>x.onclick=()=>openView(x.dataset.go));$$('.close').forEach(x=>x.onclick=()=>x.closest('dialog')?.close());document.addEventListener('click',async e=>{const b=e.target.closest('[data-command]');if(b)dialog(b.dataset.command);const asset=e.target.closest('[data-asset]');if(asset)openAsset(asset.dataset.asset);const international=e.target.closest('[data-instrument]');if(international)openInstrument(international.dataset.instrument);const updateInternational=e.target.closest('[data-update-instrument]');if(updateInternational){await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'atualizar_instrumento',ticker:updateInternational.dataset.updateInstrument})});alert('Atualização iniciada. Consulte o Histórico para acompanhar.')}const progress=e.target.closest('[data-show-progress]');if(progress)showProgress(progress.dataset.showProgress);const scan=e.target.closest('[data-detail-scan]');if(scan)executeAssetAction('forcar_documentos',scan.dataset.detailScan);const update=e.target.closest('[data-detail-update]');if(update)executeAssetAction('atualizar_ativo',update.dataset.detailUpdate);const process=e.target.closest('[data-process-document]');if(process){if(!confirm('Enviar somente este documento para classificação e organização no Google Drive?'))return;process.disabled=true;process.textContent='Enviando…';try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'organizar_documento_drive',document_id:process.dataset.processDocument})});process.textContent='✓ Enviado';alert(result.message||'Documento enviado para o Drive.');setTimeout(()=>{loadDocuments();loadPendencias()},1200)}catch(err){process.disabled=false;process.textContent='Salvar no Drive';alert(err.message)}}const edit=e.target.closest('[data-edit-document]');if(edit){const novo=prompt('Novo tipo/título do documento. O arquivo será renomeado no Drive quando houver link.',edit.dataset.currentType||'');if(!novo||novo.trim()===(edit.dataset.currentType||'').trim())return;edit.disabled=true;try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'corrigir_tipo_documento',document_id:edit.dataset.editDocument,tipo_documento:novo.trim()})});alert(result.message||'Documento atualizado.');loadDocuments()}catch(err){edit.disabled=false;alert(err.message)}}});$('#refresh').onclick=refresh;$('#refresh-storage').onclick=()=>loadStorage(true);$('#refresh-history').onclick=loadHistory;$('#refresh-market').onclick=loadMarket;$('#refresh-all-instruments').onclick=async()=>{try{const r=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'atualizar_instrumentos'})});alert(r.message)}catch(e){alert(e.message)}};$('#filter-assets').onclick=loadAssets;$('#open-review').onclick=()=>{$('#document-status').value='AGUARDANDO_REVISAO';loadDocuments()};$('.mobile-menu').onclick=()=>$('.sidebar').classList.toggle('open');$('#filter-documents').onclick=()=>loadDocuments();
$('#instrument-opportunities').onclick=loadInstrumentOpportunities;$('#refresh-stock-opportunities').onclick=loadStockOpportunities;$('#add-monitored-asset').onclick=()=>{$('#monitor-result').textContent='';$('#monitor-dialog').showModal()};$('#save-connection').onclick=()=>{state.api=$('#api-url').value.trim();state.token=$('#api-token').value.trim();sessionStorage.setItem('roboApi',state.api);sessionStorage.setItem('roboToken',state.token);sessionStorage.setItem('roboTokenExpiraEm',String(Date.now()+SESSAO_MS));if($('#remember-device').checked){localStorage.setItem('roboApi',state.api);localStorage.setItem('roboToken',state.token);localStorage.setItem('roboTokenExpiraEm',String(Date.now()+LEMBRADO_MS))}else{localStorage.removeItem('roboApi');localStorage.removeItem('roboToken');localStorage.removeItem('roboTokenExpiraEm')}refresh()};$('#disconnect').onclick=()=>{state.api=DEFAULT_API;state.token='';sessionStorage.removeItem('roboApi');sessionStorage.removeItem('roboToken');sessionStorage.removeItem('roboTokenExpiraEm');localStorage.removeItem('roboApi');localStorage.removeItem('roboToken');localStorage.removeItem('roboTokenExpiraEm');$('#api-token').value='';$('#api-url').value=DEFAULT_API;$('#remember-device').checked=false;setConnection('neutral','Sem conexão')};
$$('[data-document-class]').forEach(input=>input.addEventListener('change',toggleDocumentClassFields));
$('#command-form').addEventListener('submit',async e=>{e.preventDefault();const b=$('#execute'),action=$('#command-action').value,payload={action,ticker:$('#ticker').value.trim().toUpperCase(),period:$('#period').value.trim()};if(action==='buscar_documentos_workflow'){payload.asset_classes=$$('[data-document-class]:checked').map(x=>x.value);payload.document_types={ACAO:[],FII:[]};$$('[data-workflow-type]:checked:not(:disabled)').forEach(x=>payload.document_types[x.dataset.workflowType].push(x.value));payload.days=Number($('#document-workflow-days').value)}b.disabled=true;$('#command-result').textContent=action==='buscar_documentos_workflow'?'Salvando configuração e enviando workflow…':'Enviando comando…';try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify(payload)});$('#command-result').textContent='✓ '+(result.message||'Comando enfileirado.');$('#command-result').className='ok';refresh()}catch(err){$('#command-result').textContent='⚠ '+err.message;$('#command-result').className='error'}finally{b.disabled=false}});
$('#classify-form').addEventListener('submit',async e=>{e.preventDefault();const id=$('#classify-document-id').value,tipo=$('#classify-type').value,b=$('#classify-save');if(!id||!tipo){$('#classify-result').textContent='Escolha um tipo oficial.';return}b.disabled=true;$('#classify-result').textContent='Baixando e organizando no Drive…';try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'corrigir_tipo_documento',document_id:id,tipo_documento:tipo})});$('#classify-result').textContent='✓ '+(result.message||'Documento organizado.');setTimeout(()=>{$('#classify-dialog').close();loadDocuments();loadPendencias()},700)}catch(err){$('#classify-result').textContent='⚠ '+err.message}finally{b.disabled=false}});$('#monitor-form').addEventListener('submit',async e=>{e.preventDefault();const b=$('#save-monitored-asset');b.disabled=true;$('#monitor-result').textContent='Incluindo no acompanhamento…';try{const result=await api('/api/admin/commands',{method:'POST',body:JSON.stringify({action:'adicionar_ativo_acompanhado',ticker:$('#monitor-ticker').value.trim().toUpperCase(),asset_type:$('#monitor-type').value,external_symbol:$('#monitor-external').value.trim().toUpperCase()})});$('#monitor-result').textContent='✓ '+(result.message||'Ativo incluído.');setTimeout(()=>{$('#monitor-dialog').close();loadAssets()},900)}catch(err){$('#monitor-result').textContent='⚠ '+err.message}finally{b.disabled=false}});refresh();

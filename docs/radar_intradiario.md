# Radar intradiário — piloto de alertas privados

Este recurso é separado do Radar de fechamento, da atualização noturna e
da varredura geral de documentos. Não grava preços em tabelas de EOD
nem substitui o fechamento oficial do ativo. Não é recomendação de
compra/venda e não afirma uma causa apenas pela coincidência temporal.

## O que faz

- Em horário conservador do pregão B3 (Brasília), consulta a lista curta de
  ativos. Usa a cotação do provedor Yahoo com horário de referência por
  ativo; não consome a cota BRAPI autenticada compartilhada com o EOD.
- Confere a moeda, ticker, horário/data da cotação, fechamento canônico
  do pregão anterior e comparabilidade. Dados atrasados além da tolerância,
  sem hora ou inconsistentes não viram alertas. O provedor pode atrasar
  os dados: **não é um serviço em tempo real**.
- A referência inicial de variação absoluta é 7%, tanto queda quanto alta,
  configurável. Eventos corporativos conhecidos e unidades especiais
  são tratados conservadoramente; ausência de registro não prova
  ausência de evento.
- Para cada movimento identificado procura contexto oficial recente do
  mesmo ativo no índice de documentos do Neon, no Drive sob a raiz
  autorizada e consulta atual e delimitada nas fontes oficiais FNET/CVM. Retorna
  documentos, links e trechos materiais verificados, sem inferir causa
  exclusiva. Nesta versão a busca oficial documental cobre FII e ação; ETF/BDR
  podem ter detecção de preço, mas contexto documental não suportado informa
  INCONCLUSIVO. A pesquisa é limitada; documento ausente e pesquisa
  inconclusiva são resultados distintos. Não chama um modelo de IA.
- No modo live, persiste a ocorrência em uma tabela intradiária separada
  (outbox) com deduplicação por pregão, ativo/classe, direção e limiar. Só a
  transição atômica PENDENTE → EM_ENVIO permite a tentativa privada de
  envio ao administrador. Após tentativa, registra ENVIADO, FALHA ou
  INCERTO. Pode recuperar PENDENTE do mesmo pregão (com valores originais gravados). Não reenvia estados ambíguos e não envia para grupos/canais.
- No modo sombra nunca grava ocorrências e nunca chama Telegram. A sessão
  PostgreSQL da CLI é read-only. Nos logs do GitHub, que podem ser públicos,
  apresenta somente diagnóstico, ticker, data/hora, variação, fonte e
  status/contagem documental, não o texto/URL privado do Drive ou segredos.

## Replay offline

Os testes cobrem o print fornecido: TRXF11, 30/12/2026 às 12:08:15 BRT,
R$ 43,81 vs. R$ 47,18, variação de aproximadamente -7,14%.
O fato relevante FNET 1423398 informa R$ 0,60 por cota. A comparação
contra valor anterior só pode aparecer se o próprio contexto trouxer
evidência verificada. O teste integra detecção, documento, renderização
e claim do outbox com dependências simuladas; não consulta fontes reais
nem envia Telegram.

Executar os testes (ambiente isolado):
```sh
python -m unittest discover -s tests -p 'test_radar_intradiario*.py'
python -m unittest discover -s tests -p 'test_contexto_movimento*.py'
```

## Ativação controlada

O cron regular do workflow `radar-intradiario.yml` nasce inativo; uma execução
manual na main é sempre sombra. O cron é aproximadamente a cada 30
minutos, dias úteis, 10h15–16h45 BRT, e a checagem local evita feriados,
horários inválidos e execuções atrasadas. O GitHub não garante disparo
no minuto exato.

1. Em ambiente isolado, aplicar a migration intradiária
   `python -m scripts.aplicar_migrations --arquivo 0044_radar_intradiario_movimentos --dry-run`
   pelo runner habitual, primeiro em dry-run e depois sem essa opção, **somente
   contra DATABASE_URL do branch Neon de teste**. Não aplicar migrations
   em produção para testar. Validar a tabela/índice único e transições.
2. Com o branch de teste configurado, executar `python -m scripts.radar_intradiario`
   em horário de pregão ou rodar replay/testes isolados. A CLI usa o
   mesmo provedor e módulos do workflow. Verificar fonte e horário
   confiáveis, documento oficial e status de Drive, ausência de writes
   no modo sombra; validar também a recusa fora da janela.
3. Após revisão e integração aprovada, manter o modo live desabilitado.
   Configurar secrets existentes de DATABASE_URL e, se disponível, OAuth
   do Drive (CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN, DRIVE_ROOT_FOLDER_ID).
   O sistema não altera documentos no Drive. Se faltarem credenciais,
   a busca de Drive informa indisponibilidade.
4. Rodar manualmente a sombra na main em horário de pregão, verificar
   diagnóstico real e disponibilidade do provedor; só adiantar o cron
   mediante autorização do proprietário com
   `RADAR_INTRADIARIO_ENABLED=1`. Mantê-lo em sombra por pelo menos
   um pregão normal e avaliar falhas, atraso, cobertura e custo de consulta.
5. Somente após aprovação explícita do modo live, aplicar a migration
   verificada no Neon de produção pelo procedimento autorizado, verificar
   TELEGRAM_ADMIN_ID (ID individual positivo, sem valor padrão), e usar
   `RADAR_INTRADIARIO_LIVE=1`. O workflow precisa dos **dois gates** e
   só envia em cron da main; dispatch manual é sempre sombra.
   A CLI também exige `--live` e os dois gates.
6. Desativar sem remover dados: ajustar `RADAR_INTRADIARIO_LIVE=0`
   (sombra) ou `RADAR_INTRADIARIO_ENABLED=0` (cron sem job). Não há
   integração com rankings EOD, atendimento público, alertas editoriais
   ou posts automáticos.

### Exceção temporária: um pregão em sombra, 04/01/2027

Após autorização de teste em sombra, três expressões cron especiais
cobrem exclusivamente o próximo pregão de segunda-feira, 04/01/2027:
10h15, 10h45 e 11h15–16h45 de Brasília (até 14 execuções previstas).
O job `sombra_20270104` começa verificando data e hora reais de Brasília
antes de checkout, instalação de dependências ou steps que acessam
credenciais. Só executa na data exata de 2027 e na janela 10h15–16h54;
atrasos para outro dia/fora da janela e novas tentativas são descartados.
A rotina não depende das variáveis de ativação, usa apenas TRXF11 e
limiar de 7%, e sempre força sombra; o cron normal mantém os dois gates
depois da exceção. Não passa credenciais do Telegram nem faz writes
no banco/outbox.

No primeiro disparo (10h15), em step separado, roda também
`python -m scripts.radar_intradiario_smoke`. É um smoke documental
retrospectivo somente leitura, com corte em 30/12/2026 às 12:08:15 BRT;
não é cotação do pregão atual. Procura o protocolo público 1423398,
e registra somente contagem/status de pesquisa, se o documento contém
trecho material e se o Drive foi confirmado/lido. Sem textos privados,
links do Drive, cotação simulada persistida ou Telegram. Pesquisa parcial
aparece como tal mesmo quando o preço atual não cruza o limiar.

Após a sessão, verificar os logs e remover a exceção cron temporária.
Mesmo se não removida, a guarda do ano/data impede repetir em janeiro de
outros anos. **Não** habilita automaticamente o modo live nem o cron
regular; sua ativação continua dependendo de aprovação e configuração
separadas.

### Variáveis do repositório

| Variável | Padrão | Finalidade |
|---|---|---|
| RADAR_INTRADIARIO_ENABLED | 0 | Autoriza execução cron |
| RADAR_INTRADIARIO_LIVE | 0 | Autoriza writes/outbox/Telegram privado junto do primeiro gate |
| RADAR_INTRADIARIO_TICKERS | FII:TRXF11 | Lista de até 5 ativos, separados por vírgula: CLASSE:TICKER |
| RADAR_INTRADIARIO_LIMITE | 7.00 | Magnitude percentual absoluta; configure entre 3 e 25 |

Não configurar token BRAPI para a CLI piloto. Não orientar ampliação
da cobertura sem medir os limites e a disponibilidade do provedor.
A base não é atualizada por esta rotina; se faltar fechamento canônico
do último pregão, a cotação não será comparável.

### Incidentes

- INDISPONIVEL/PARCIAL: uma fonte ou base não permitiu uma comparação.
  Consulte diagnóstico; não force nova consulta em massa.
- PARCIAL_DOCUMENTAL: uma fonte documental/Drive ou leitura não pôde ser confirmada;
  status parcial mesmo se a cotação válida tiver sido entregue.
- SEM_DOCUMENTO_CONHECIDO / INCONCLUSIVO no contexto: não há documento
  confirmado na janela ou alguma fonte não permitiu concluir; jamais
  interpretar como causa conhecida.
- PENDENTE antes do claim pode ser retomado no mesmo pregão; PENDENTE de sessão anterior,
  EM_ENVIO após interrupção, FALHA ou INCERTO não têm retentativa automática. Confirme estado, timestamp e recepção privada antes de
  qualquer ação manual; não apague ocorrência nem force reenvio, pois
  um erro de resposta pode acontecer após a entrega.
- O piloto não detecta todas as oscilações entre amostras nem promete
  notícia na hora da publicação. Sem dados comparáveis, não alerta.

A integração e os testes locais/CI não comprovam credenciais,
latência/cobertura em produção ou recepção real no Telegram; essas
etapas são verificáveis depois da ativação controlada.

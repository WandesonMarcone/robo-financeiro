# Robô Financeiro

Ecossistema de coleta, classificação e consulta de dados da B3 (FIIs e ações).

> **Não é um robô de trading.** O sistema não compra nem vende nada. Ele coleta
> documentos oficiais (FNET/B3 e CVM), classifica PDFs com IA, organiza o acervo
> no Google Drive, grava os dados no Neon (PostgreSQL) e no Google Sheets, e
> atende consultas pelo bot do Telegram e pelo painel web admin
> (Central de Controle).

Bot do Telegram: **@MinhaCarteiraAutomatizada_bot** · Serviço no Render:
`robo-fii-v2.onrender.com` · Atualizado em 08/12/2026.

---

## 1. O que o sistema faz

- **Coleta documental:** varredura diária da FNET (FIIs) e da CVM (IPE de ações),
  com os PDFs organizados no Drive em `Documentos / Tipo / Ticker / Ano / Mês`.
- **Classificação com IA (Groq):** duas checagens independentes, catálogo fixo de
  tipos de documento. Só há gravação automática quando as duas checagens
  concordam e a confiança é ≥ 80; sem acordo, o documento vai para revisão
  (`AGUARDANDO_REVISAO`) e nada é inventado.
- **Extração gerencial de FIIs:** WALT, alavancagem, lista de inquilinos (com %
  da receita) e vacância, extraídos dos relatórios gerenciais com dupla
  checagem. Cada número precisa vir com um trecho literal do relatório que o
  comprove; campo ausente vira `null` e a planilha recebe
  "Não informado no gerencial". Em divergência entre as duas passagens,
  **nada é gravado**.
  - **Fundos de papel, por campo:** WALT, inquilinos e vacância não se aplicam
    e são pulados sem chamada de IA ("N/A — fundo de papel"); a alavancagem
    **se aplica** e é extraída com uma única chamada reduzida, só com esse campo.
  - Nomes de inquilinos são normalizados antes da comparação
    (ex.: "Grupo Carrefour" → "Carrefour").
- **Dados de mercado:** cotações e indicadores de FIIs e ações (Fundamentus e
  Yahoo Finance como fontes, com fallback), snapshots de fechamento (EOD) e
  ranking diário de mercado amplo, com alertas de movimento ao admin.
- **Consultas:** bot do Telegram com menus, favoritos, alertas e Central de
  Controles (usuários, notificações e revisões); painel admin via API Flask.

## 2. Arquitetura

Dois processos independentes:

| Entrada | Onde roda | Papel |
|---|---|---|
| `main.py` | Render (Flask + Gunicorn) | Webhook do Telegram, API admin (`services/admin_api.py`), API de carteira (`services/portfolio_api.py`) |
| `app.py` | — (órfão hoje) | Garimpo de oportunidades (FIIs/ações) e alertas. **Nenhum workflow do GitHub Actions o chama atualmente** — o garimpo de oportunidades hoje roda por `scripts/` nos workflows (ver § 3). Registrar isso aqui é intencional: ou `app.py` volta a ser usado, ou é removido. |

### Agendamento e implantação da coleta documental

O Render atende HTTP. Não há cron interno no main.py. GitHub Actions executa
as rotinas. Confira no cron-job.org os disparos externos via workflow_dispatch
antes de mudar a agenda. Horários no YAML são UTC. A descoberta e o processamento rodam juntos. De segunda a sexta
os horários de Brasília são 08h30, 12h30, 17h30, 20h30 e 22h30.
Aos sábados e domingos há uma rodada às 20h30. O Actions pode atrasar.
Na FNET a primeira execução útil usa a janela do painel e as outras
consultam desde ontem. Ações e FIIs usam os tipos habilitados pelo operador.
A descoberta agendada avisa apenas o administrador privado configurado,
antes do OCR, sobre protocolos prioritários de hoje e ontem recém-inseridos.
O aviso usa links oficiais. A confirmação de armazenamento vem depois.
Em caso de falha do Telegram, consulte a Central. Eventos posteriores ao
último ciclo dependem da rodada seguinte. Não há garantia de entrega diária.

**Implantação** — antes de atualizar os serviços e as rotinas, aplicar a
migração aditiva `migrations/versions/0042_rastreio_documental.sql` em ambiente
de teste e depois em produção pelo procedimento de migrations do projeto.
Se a versão anterior precisar ser restaurada, manter as colunas novas.
Não execute scripts de exclusão ou reenvio de arquivos antigos.

- O ZIP anual IPE é reconciliado com os registros do banco. A atualização da
  base pode ser semanal. A consulta RAD usa o código CVM por emissora.
  Começa por hoje e inclui ontem nas buscas curtas. Na primeira rotina útil
  e na busca manual, reconcilia até quatro datas. A ausência da variável
  CVM_RAD_ATIVO no Actions habilita o RAD. Use o valor 0 para suspender.
  Se o portal exigir interação, a coleta complementar para e registra
  cobertura parcial. O ZIP e o RAD podem funcionar independentemente.
  O aviso de protocolo usa a data de entrega. Confira a publicação no RI.
- A competência orienta a pasta. A entrega, quando informada, governa a janela.
  O nome histórico data_publicacao não comprova a divulgação. Os campos novos
  separam data_referencia, data_entrega, entregue_em, descoberto_em e
  drive_criado_em. Não estimar horas se a fonte informa só uma data.
- Execute `python -m scripts.atraso_drive` para consultar documentos salvos
  com entrega nos últimos 30 dias. O JSON separa mesmo dia, dia seguinte e
  dois dias ou mais em Brasília. Faltas de dados e datas invertidas ficam
  à parte. A criação de um arquivo reaproveitado pode preceder a coleta.
  O protocolo pode divergir da primeira publicação no RI.
- Cada classe pode consumir até cinco lotes de 20. A execução interrompe novos
  itens ao atingir o orçamento de 25 minutos, com tempo adicional para finalizar
  o item e registrar os resultados. Adiamentos ou falhas suspendem novos lotes
  da classe. O Telegram exibe saldo e pendências descobertas há mais de 24h.
  Itens legados sem data de descoberta têm contagem própria.
- Aprovação editorial exige checagem na fonte pública. Uma cópia no Drive
  não confirma atualidade. Use `python -m scripts.pauta_muse` para selecionar
  candidatos documentais sem expor PDFs privados, textos ou dados pessoais.
  Saída para revisão humana, sem enviar mensagens ou publicar automaticamente.

- A rota raiz (`/`) responde `Bot Institucional Ativo e Operante!`.
- O webhook do Telegram usa um caminho opaco (`/telegram/<sha256>` do segredo
  ou do token) e, quando `TELEGRAM_WEBHOOK_SECRET` está definido, a origem é
  verificada pelo cabeçalho `X-Telegram-Bot-Api-Secret-Token`.
- `create_all` só roda com `CRIAR_TABELAS=1`. Importar `main` em testes não
  agenda jobs nem registra webhook.

### Dados

- **Neon (PostgreSQL via SQLAlchemy):** documentos, ativos, snapshots
  (`snapshots_acoes` / `snapshots_fiis`), alertas, usuários, favoritos e
  catálogo. O schema de produção não é alterado no boot.
- **Google Sheets — planilha "Investimento":** `BD_FIIs` (34 FIIs
  acompanhados), `BD_Acoes` e abas de apoio. A extração gerencial grava
  WALT (col. K), alavancagem (col. L) e inquilinos (col. J) na linha mais
  recente do fundo.
- **Google Drive:** PDFs organizados por tipo/ticker/ano/mês, pasta de revisão
  e cache de logos.

## 3. Workflows do GitHub Actions (10, ativos)

| Workflow | O que faz | Agendamento (BRT) |
|---|---|---|
| `varredura-fnet-diaria.yml` — Documentos: descoberta e processamento | Descobre documentos novos (FNET/CVM) e processa os pendentes | seg–sex às 08h30, 12h30, 17h30, 20h30 e 22h30. Sáb e dom às 20h30 |
| `atualizacao-noturna.yml` — Mercado: atualização noturna | Atualiza ações e FIIs (cotações/indicadores) em lotes | seg–sex, 19:15 |
| `mercado-amplo-eod.yml` — Mercado amplo: fechamento e movimentos | Importa o fechamento (Brapi) e gera o ranking diário; ranking semanal aos sábados | importar seg–sex ~02:00; semanal sáb 09:00 |
| `mercado-oportunidades.yml` — Mercado: oportunidades | Varredura de oportunidades de ações e FIIs | dias úteis, 10h/12h/14h/16h/18h; sáb 09:00 |
| `cadastro-cvm-semanal.yml` — Cadastro CVM | Sincroniza fundos e CNPJs da CVM | sábado, 09:00 |
| `fundamentos-valuation.yml` — Fundamentos para valuation | Sincroniza CNPJs, migra fundamentos consolidados e espelha capital emissor | trimestral, dia 15 de jan/abr/jul/out, 02:37 |
| `atualizacao-isolada.yml` — Atualização isolada de ativo | Atualiza um único ativo, sob demanda | manual |
| `recompor-historico-precos.yml` — Recompor fechamentos ausentes | Recompõe fechamentos que faltaram, sem gastar cota da Brapi | manual |
| `test-fluxos-isolados.yml` — Testes de fluxos isolados | Testes de fluxos isolados do sistema | manual / em PR |
| `pages-central-controle.yml` — Publicar Central de Controle | Publica o painel admin (GitHub Pages) | em push no painel |

Detalhes de cada workflow estão nos arquivos em `.github/workflows/`.
Os testes de PR rodam em `test-fluxos-isolados.yml` / no workflow de testes.

## 4. Calendário de atualização dos dados

| Dado | Frequência |
|---|---|
| Cotações e indicadores de mercado | dias úteis (noturna + mercado amplo) |
| Varredura FNET (documentos novos) | diária, dias úteis |
| Informe mensal de FIIs (CVM) | dia 12 de cada mês |
| WALT, alavancagem e inquilinos | só quando chega um relatório gerencial novo |
| Fundamentos / valuation | trimestral |

## 5. Correções recentes (já na `main`)

- **PR #136 — Extração gerencial de FIIs:** `services/extracao_gerencial_fiis.py`
  (dupla checagem, regra por campo para fundos de papel), `motor_ia.py` passou
  a delegar para a IA real (antes devolvia um resumo fixo) e backfill via
  `scripts/extrair_gerencial_fiis.py`.
- **PR #137 — Falhas dos workflows de 05/12:** EOD passa a usar o último
  pregão confirmado, retry com backoff e reembolso de cota da Brapi em falha,
  cobertura tolerante (alerta em vez de falha) e correção do erro
  `Decimal is not JSON serializable` no ranking diário.
- **PR #138 — Normalização de inquilinos:** nomes normalizados antes da
  comparação da dupla checagem, com as divergências expostas no resumo da
  execução e no `BD_Logs`.
- **PR #139 — Importar usa o último pregão:** `scripts/mercado_amplo_eod.py`
  ganhou `referencia_importar()` — com `--data` explícito respeita a data
  informada; sem `--data`, resolve o último pregão pelos índices da B3
  (com fallback para o último dia útil) e falha **antes** de consumir a cota
  da Brapi se a fonte estiver desatualizada.

## 6. Pontos conhecidos / limitações atuais

Sem esconder — estes são os itens abertos acompanhados no espaço
"Robô Financeiro — Correções e Melhorias":

- **Agendador do GitHub instável em 06–08/12/2026:** execuções agendadas
  chegaram com horas de atraso ou nunca foram criadas (oportunidades,
  import do mercado amplo, noturna). Não é erro do YAML nem do código do
  robô; os fechamentos de 06 e 07/12 precisam ser recompostos.
- **Validação do Decimal ainda pendente:** a correção entrou no PR #137, mas
  o caminho de código ainda não executou em produção. Próximo passo: rodar
  `importar` e depois `diário` (agora com a correção de data do PR #139).
- **Extração gerencial ainda diverge:** no teste real de 07/12, GGRC11,
  TRXF11 e GARE11 divergiram na dupla checagem e nada foi gravado. O gargalo
  agora é a estabilidade da extração (WALT, inquilinos lidos de gráficos,
  classificação tijolo/papel), não a normalização.
- **Noturna com cobertura incompleta (08/12):** só 8 de 97 ações atualizadas —
  o orçamento de lote de 180 s estourou. Os FIIs avançaram; as ações, não.
- **Scraper regrava vacância e classificação todo dia:** as colunas H e B/C
  da `BD_FIIs` são reescritas pelo `scraper_fiis` a partir do Fundamentus,
  então correções manuais de vacância (XPML11 5,3%, XPLG11 3,9%) e de
  classificação podem reverter no próximo ciclo enquanto o scraper não for
  corrigido.
- **Outros achados de auditoria em aberto:** duplicatas antigas de documentos
  de ações (01-04/12) ainda no banco — o dedup foi fechado (braço legado
  que repara a linha sem `url_origem`), falta a limpeza das linhas
  legadas redundantes; documentos em
  `ERRO_DRIVE`/`ERRO_DOWNLOAD` nunca voltam à fila; token Bearer admin único
  e compartilhado; migrações 0001–0007 com lacunas e números duplicados;
  campos do Neon (vacância física/financeira, receita de imóveis etc.)
  existem no modelo mas nunca são preenchidos pelo `coletor_fiis.py`.

## 7. Variáveis de ambiente

Nunca versionar tokens, senhas ou URLs reais. Token do bot e `DATABASE_URL`
vivem apenas como variáveis de ambiente / secrets — **não estão no repositório**.

### Render (`main.py`)

- Obrigatórias: `TELEGRAM_BOT_TOKEN`, `DATABASE_URL` (normalizada para
  `postgresql+psycopg://`; sem fallback silencioso para SQLite).
- Acesso: `TELEGRAM_ADMIN_ID`, `TELEGRAM_USUARIOS_LIMITADOS`,
  `TELEGRAM_CHATS_AUTORIZADOS`.
- Opcionais: `WEBHOOK_BASE_URL`, `PORT`, `GROQ_API_KEY`, `LOGO_DEV_TOKEN`,
  `LOGO_DEV_SECRET_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`,
  `OPENAI_BASE_URL`, `CLIENT_ID`, `CLIENT_SECRET`, `REFRESH_TOKEN`,
  `DRIVE_ROOT_FOLDER_ID`, `DRIVE_LOGOS_FOLDER_ID`, `GOOGLE_CREDS`,
  `EOD_SNAPSHOTS`.
- Flags: `CRIAR_TABELAS=1`. `ROBO_INICIAR_NO_IMPORT=1` é opt-in extra;
  no Gunicorn/Render o boot completo já dispara sem a flag.

### GitHub Actions

Secrets: `GOOGLE_CREDENTIALS`, `TELEGRAM_BOT_TOKEN`, `GROQ_API_KEY`,
`LOGO_DEV_TOKEN`, `LOGO_DEV_SECRET_KEY`, `CLIENT_ID`, `CLIENT_SECRET`,
`REFRESH_TOKEN`, `DRIVE_ROOT_FOLDER_ID`, `DATABASE_URL`.
(`GEMINI_API_KEY` existe no workflow sem uso no código.)

## 8. Execução local e testes

```bash
# Preparar ambiente
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Variáveis mínimas
export TELEGRAM_BOT_TOKEN=<seu-token>
export DATABASE_URL=<sua-url-neon>
export GROQ_API_KEY=<sua-chave>

# Servidor
python main.py

# Garimpo manual (app.py hoje não é chamado por nenhum workflow)
python app.py

# Testes (sem rede, sem Neon, Drive mockado)
python -m unittest discover -s tests
```

- Sem `GROQ_API_KEY` o bot sobe; só as operações de IA falham.
- `tests/test_catalogo_postgres.py` é ignorado sem `TEST_DATABASE_URL` local
  (nunca apontar para o Neon de produção nos testes).

## 9. Permissões

Chats fora de `CHATS_AUTORIZADOS` são descartados em `bot/loader.py` antes de
qualquer handler. O papel vem só do Telegram ID.

| Papel | Escopo |
|---|---|
| `admin` | Tudo do user + varreduras, revisão, controles, cadastro, reset. |
| `user` | `/menu`, `/start`, `/relatorios`, `/docs`, `/help`, favoritos e consultas. |

## 10. Banco e migrações

Acesso preguiçoso em `pipeline_dados/conexao.py`. A aplicação não migra
sozinha: migrations são aplicadas pelo operador com
`python -m scripts.aplicar_migrations` (ou `--dry-run` / `--check` para
conferir antes), com backup, na ordem do nome do arquivo
(`migrations/versions/*.sql`, 0001–0035). Cada aplicação é registrada no
ledger `schema_migrations` na mesma transação do SQL — ver
`migrations/README.md` para o estado atual, a convenção de version, o
caso pendente (0007) e a 0011 removida do repo em 08/12/2026. Detalhes do schema em
`docs/neon-schema-modelo.md` (somente referência; não executar).

## 11. Estrutura (resumo)

| Pasta / arquivo | Papel |
|---|---|
| `main.py` / `app.py` | Servidor Flask + webhook / garimpo (órfão — ver § 2) |
| `config.py` | Constantes, papéis, favoritos, catálogos de tipos de documento |
| `atualizador_documentos.py` | Fila B3/banco/IA/Drive: dupla classificação, lote IA |
| `bot/` | Telegram: cadastro, menus, favoritos, controles, revisões |
| `modules/` | Scrapers (FIIs/ações), Drive, PDF, IA pontual, EOD |
| `pipeline_dados/` | Banco, coletores (FNET/CVM/B3), repositórios, catálogo |
| `services/` | Orquestração, extração gerencial, dashboards, APIs admin/carteira |
| `scripts/` | CLIs dos workflows (mercado amplo, varreduras, noturna, backfills) |
| `.github/workflows/` | Os 10 workflows do § 3 |
| `migrations/` / `docs/` | Migrações SQL e documentação de schema |
| `tests/` | Testes sem rede, Drive injetável, SQLite em memória |

## 12. Tecnologias

Python 3.12; Flask, Gunicorn; pyTelegramBotAPI; pandas, requests,
yfinance, BeautifulSoup4; gspread e google-api-python-client; Groq; PyPDF2 /
PyMuPDF / pdfplumber; SQLAlchemy + PostgreSQL (Neon); Render + GitHub Actions.

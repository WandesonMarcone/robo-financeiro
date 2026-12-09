# Migrations do Neon — controle de schema

## O ledger (`schema_migrations`)

Toda migration aplicada é registrada na tabela `schema_migrations`:

| Coluna | Tipo | Descrição |
|---|---|---|
| `version` | `VARCHAR(255)` PK | Nome do arquivo sem `.sql` (ex.: `0035_catalogo_acoes_fiis`) |
| `aplicada_em` | `TIMESTAMP NOT NULL DEFAULT now()` | Quando a aplicação foi registrada |

**Convenção de `version`: o nome do arquivo, não o número.** Os números
0012, 0027, 0031 e 0032 existem duas vezes em `migrations/versions/` —
são arquivos diferentes que receberam o mesmo número por acidente, e os 8
foram aplicados. Usar o nome do arquivo como `version` dá uma linha por
arquivo e torna a duplicata de número impossível. **Nunca renomear
arquivos de migration**: quem já rodou o arquivo com o nome antigo não
casaria mais com o ledger.

O ledger só cobre `migrations/versions/` do robo-financeiro. A
carteira-consolidada tem migrations próprias e não entra aqui — com duas
exceções que SÃO do robô e estão no ledger: as views
`carteira_api.capital_acoes` (`0031_carteira_capital_acoes`) e
`carteira_api.gerenciais_fiis` (`0032_carteira_gerenciais_fiis`).

## Estado atual

Após o backfill de 08/12/2026, o ledger tem **40 linhas**: a linha antiga
`5b_snapshots_mercado` (de 20/08/2026, do esquema de nomes anterior às
migrations numeradas) + 37 migrations verificadas uma a uma contra o
banco real (0001–0035, incluindo as 8 dos números duplicados) + a 0036
e a 0037, aplicadas em 08/12/2026 (ver abaixo). O diretório
`migrations/versions/` tem **34 arquivos** — a 0011 foi removida do repo
em 08/12/2026 (ver abaixo) e as 0001–0006 não têm arquivo. A 0038
(`0038_cnpj_ativos_cadastro`) foi criada em 08/12/2026 e está
**pendente** de aplicação (ver seção 0038 abaixo).

**Atenção às datas:** a `aplicada_em` das 37 linhas do backfill é a data
do backfill (08/12/2026), **não** a data real em que cada migration foi
aplicada — as datas reais se perderam junto com o controle antigo. Não
interprete essas datas como "quando a migration foi aplicada".

## Como aplicar

A aplicação NUNCA roda no boot (política do README §10): a app não migra
sozinha. O operador aplica manualmente com o runner:

```bash
# Conferir o que está pendente (não escreve nada)
python -m scripts.aplicar_migrations --dry-run

# Sair com erro se houver pendente (para o CI)
python -m scripts.aplicar_migrations --check

# Aplicar tudo o que está pendente (com backup antes)
python -m scripts.aplicar_migrations

# Aplicar só um arquivo
python -m scripts.aplicar_migrations --arquivo 0036_nova_tabela
```

Para cada migration pendente, o SQL do arquivo e o registro no ledger
acontecem **na mesma transação**: se qualquer parte falhar, nada daquela
migration é aplicado (nem o SQL, nem a linha no ledger). Requer
`DATABASE_URL` (string de conexão do Neon). Testes: `tests/test_aplicar_migrations.py`
e o job `migrations-postgres` em `.github/workflows/test-fluxos-isolados.yml`.

## Casos especiais (decisões do usuário)

### 0007 — lacuna conhecida
Não existe arquivo nem referência em lugar nenhum do repo; o conteúdo é
desconhecido. **Fora do ledger de propósito.** Se um dia for preciso
registrá-la, usar `'0007'` com a observação "conteúdo desconhecido,
estado-base presumido aplicado" — sem inventar o que ela era.

### 0011 — removida do repo em 08/12/2026
O arquivo `0011_classificacoes_ativos.sql` criaria a tabela
`classificacoes_ativos`, que **não existe** no banco e **nenhum código**
referencia — verificado em 08/12/2026 por busca de código em todos os
repositórios do usuário (1 único resultado: o próprio arquivo) e por
consulta ao `information_schema` do Neon. Por decisão do usuário, o
arquivo foi **apagado do repo** em 08/12/2026 em vez de aplicado: criar
uma tabela vazia que ninguém usa não tinha benefício, e manter o arquivo
faria o `--check` do runner reportar uma migration pendente para sempre.
O arquivo continua recuperável pelo histórico do Git (blob
`6497c8ff15f3a6147589556a79e00678987a39b0`). **Fora do ledger de
propósito** — não registrar como aplicada uma coisa que não foi aplicada.

### 0036 — url_origem (aplicada em 08/12/2026)

O coletor de ações deduplicava por `url_pdf == link`, mas o atualizador
sobrescreve `url_pdf` com o link do Drive depois de salvar — na coleta
seguinte o documento não era reconhecido e virava duplicata (item 10 do
espaço de Correções e Melhorias). A 0036 cria a coluna `url_origem` em
`documentos_qualitativos` (link original da fonte, nunca sobrescrito),
recupera o link original das linhas cujo `url_pdf` ainda não é Drive e
cria um índice. As linhas já processadas perderam o link original e
ficam com `url_origem` NULL; as duplicatas que já existem não são
apagadas por esta migration. **Aplicada em 08/12/2026** (coluna criada,
36 documentos com o link original recuperado, índice criado, ledger com
39 linhas); o `--check` fica verde para a 0036.

### 0037 — retry de erros de documento (aplicada em 08/12/2026)

A rotina de pendentes só seleciona PENDENTE/PENDENTE_ACAO: quem cai em
ERRO_DOWNLOAD/ERRO_DRIVE virava estado final e nenhum job voltava a
tentar (item 11 do espaço de Correções e Melhorias). A 0037 cria as
colunas `tentativas_retry` (INTEGER, padrão 0) e `ultimo_retry_em`
(TIMESTAMP, nulo) em `documentos_qualitativos`, que o job de retry usa
para o limite de 1 tentativa por dia e de 3 no total. **Aplicada em
08/12/2026** (colunas criadas, ledger com 40 linhas); o `--check` fica
verde para a 0037.

### 0038 — CNPJ em `ativos` a partir do cadastro (pendente de aplicação)

A auditoria de 08/12/2026 encontrou 64 ações e o HSRE11 com CNPJ NULL
em `ativos` (65 de 157 ativos) embora o CNPJ existisse em
`cadastro_cnpj_acoes`/`cadastro_cnpj_fiis` (item 44 do espaço de
Correções e Melhorias). A 0038 copia o CNPJ do cadastro para `ativos`
onde ele está NULL ou é um marcador `PENDENTE-<TICKER>`, com as mesmas
regras do sync de FIIs: um ticker por CNPJ (o primeiro em ordem
alfabética; ON/PN compartilham o CNPJ e a coluna é única), sem
sobrescrever um CNPJ real diferente e sem tocar no `PENDENTE-RENT4`
(decisão da 0020: RENT3 já guarda o CNPJ da Localiza). Idempotente.
**Para aplicar:** rodar o runner (`python -m scripts.aplicar_migrations`,
com backup antes, como qualquer migration); o `--check` fica verde
quando a 0038 entrar no ledger. O código que preenche na escrita já
está no `main` (sync semanal da CVM e Radar) e não depende desta
migration.

## Ressalvas da reconciliação de 08/12/2026

- **0021 (era parcial, resolvido):** a tabela `configuracoes_sistema`
  existe, mas a linha-semente `janela_documentos_dias` não estava no
  banco (só havia `alertas_mercado_config_v1` e
  `regras_documentos_coleta`). A semente foi reposta em 08/12/2026
  (INSERT com valor `'30'`, verificado por SELECT — a tabela agora tem
  3 linhas), então a 0021 está completa.
- **0023 (indeterminado):** o efeito (símbolos BTC-USD/ETH-USD) está
  presente, mas a 0022 já inseria esses valores — impossível distinguir
  o efeito da 0023. Registrada como aplicada com essa ressalva.
- **0025:** as tabelas `fundamentos_ativos` e
  `indicadores_valuation_ativos` hoje são VIEWs, mas os backups
  `fundamentos_ativos_backup_v1` e `indicadores_valuation_ativos_backup_v1`
  têm exatamente as colunas da 0025 — ou seja, foi aplicada e depois as
  tabelas foram convertidas em views por outro trabalho (provavelmente a
  Fase 7 da carteira). Registrada como aplicada com essa ressalva.
- **0020:** os 10 ativos estão no banco com os CNPJs exatos do arquivo
  (inclui o marcador `PENDENTE-RENT4`), mas os UPDATEs em
  `ativos_catalogo` não são mais visíveis — o sync da CVM reescreveu os
  CNPJs depois (formato só-dígitos).

Relatório completo da reconciliação: feito em 08/12/2026, arquivo por
arquivo, contra o Neon real (o backfill em si já foi executado no Neon
nessa mesma data e verificado: 38 linhas no ledger).


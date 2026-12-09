-- Backfill do CNPJ em `ativos` a partir dos cadastros oficiais (item 44 do espaço).
-- Auditoria de 08/12/2026: 64 ações e o HSRE11 tinham CNPJ NULL em `ativos`
-- (65 de 157 ativos) embora o CNPJ existisse em `cadastro_cnpj_acoes`
-- e `cadastro_cnpj_fiis`. Os syncs populavam o cadastro, mas nunca copiavam
-- o valor para `ativos.cnpj` — o sync de ações nem tocava na tabela, e o
-- de FIIs já copiava (services/cadastro_cnpj_fiis.py). O código que usa
-- `ativos.cnpj` falhava ou pulava esses ativos.
--
-- Regras (as mesmas do sync de FIIs):
-- * só preenche quando `ativos.cnpj` está NULL ou é um marcador `PENDENTE-<TICKER>`;
-- * `ativos.cnpj` é único no legado e ON/PN da mesma emissora compartilham o
--   CNPJ: só um ticker por CNPJ recebe o valor (o primeiro em ordem
--   alfabética, via DISTINCT ON); os demais continuam NULL;
-- * um CNPJ já guardado por outro ativo — mesmo em formato diferente
--   (com ou sem pontuação) — bloqueia o preenchimento;
-- * RENT4 fica com o marcador `PENDENTE-RENT4` de propósito: RENT3 já guarda
--   o CNPJ da Localiza e a 0020 decidiu não vincular documentos CVM a RENT4;
-- * linhas com um CNPJ real diferente do cadastro não são tocadas (divergência
--   que precisa de revisão humana, não de sobrescrita silenciosa).
-- Observação: o runner aplica o arquivo com `exec_driver_sql`, que envia
-- o SQL cru ao psycopg — por isso o curinga do LIKE está escapado como '%%'
-- (no psql, '%%' equivale ao curinga simples). Nunca escreva o curinga
-- sozinho neste arquivo: o psycopg lê até os comentários procurando placeholder.
-- Idempotente: uma segunda execução não altera nada (não há mais linhas
-- NULL/PENDENTE- com CNPJ livre no cadastro). Não cria nem altera tabelas.
-- Aplicar com o runner (`python -m scripts.aplicar_migrations`, com backup
-- antes, como qualquer migration). O código que preenche na escrita já está
-- no main e não depende desta migration.

-- Ações: um CNPJ por emissora, vários tickers (ON/PN).
WITH representantes AS (
    SELECT DISTINCT ON (c.cnpj) c.ticker, c.cnpj
    FROM cadastro_cnpj_acoes c
    JOIN ativos a ON a.ticker = c.ticker
    WHERE a.cnpj IS NULL OR a.cnpj LIKE 'PENDENTE-%%'
    ORDER BY c.cnpj, c.ticker
)
UPDATE ativos a
SET cnpj = r.cnpj
FROM representantes r
WHERE a.ticker = r.ticker
  AND NOT EXISTS (
      SELECT 1 FROM ativos x
      WHERE regexp_replace(x.cnpj, '[^0-9]', '', 'g') = r.cnpj
        AND x.ticker <> r.ticker
  );

-- FIIs: um CNPJ por fundo, sem compartilhamento entre tickers.
WITH representantes AS (
    SELECT DISTINCT ON (c.cnpj) c.ticker, c.cnpj
    FROM cadastro_cnpj_fiis c
    JOIN ativos a ON a.ticker = c.ticker
    WHERE a.cnpj IS NULL OR a.cnpj LIKE 'PENDENTE-%%'
    ORDER BY c.cnpj, c.ticker
)
UPDATE ativos a
SET cnpj = r.cnpj
FROM representantes r
WHERE a.ticker = r.ticker
  AND NOT EXISTS (
      SELECT 1 FROM ativos x
      WHERE regexp_replace(x.cnpj, '[^0-9]', '', 'g') = r.cnpj
        AND x.ticker <> r.ticker
  );


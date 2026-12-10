-- Modelo por empresa (0039): o CNPJ vira a chave da empresa e o ticker
-- passa a ser vinculado a ela; ON e PN da mesma emissora deixam de ser
-- tratados como empresas diferentes.
--
-- O que muda:
-- * `empresas` ganha a coluna `raiz` (4 letras do ticker). A raiz é a
--   chave provisória: está no próprio ticker e identifica a empresa
--   quando o CNPJ ainda não é conhecido. Verificado em 10/12/2026: nenhuma
--   raiz tem mais de um CNPJ (a raiz identifica a empresa), e só um CNPJ
--   tem duas raízes (07689002000189, EMBJ3/EMBR3, troca de ticker da
--   Embraer). O índice único em `raiz` só é criado se os dados permitirem.
-- * `ativos` ganha `criado_em` e `fonte` (auditoria futura de "quando o
--   ativo entrou e por quê"; linhas antigas ficam NULL, sem dado inventado).
-- * `documentos_qualitativos` ganha `empresa_id` (FK para `empresas`),
--   preenchido a partir do vínculo ativo -> empresa.
-- * A restrição UNIQUE de `ativos.cnpj` é removida de propósito: o CNPJ
--   agora é único por EMPRESA (em `empresas.cnpj`, que continua único) e
--   se repete em `ativos` nos tickers da mesma empresa (ON e PN). Sem
--   remover, não seria possível preencher o CNPJ em todos os tickers nem
--   normalizar o formato (58 CNPJs estavam formatados e 89 só com
--   dígitos; normalizar cria duplicatas entre irmãos).
-- * Os CNPJs de `ativos` são normalizados para só dígitos. Marcadores
--   PENDENTE-<TICKER> não são normalizados (o passo 5 os pula e o passo
--   6 os resolve pelo cadastro); normalizar um marcador o corromperia
--   para só os dígitos do ticker.
-- * Os 9 CNPJs NULL e os marcadores PENDENTE-<TICKER> são preenchidos
--   a partir de `cadastro_cnpj_acoes` (valores verificados em
--   10/12/2026, todos batem com o ticker irmão):
--   BEES4=28127603000178, BRSR6=92702067000196, BSLI4=00000208000100,
--   CLSC4=83878892000155, DEXP4=02193750000152, ISAE4=02998611000104,
--   POMO4=88611835000129, SANB4=90400888000142, SAPR4=76484013000145.
--   HSRE11 (FII) continua NULL: o CNPJ dele não está no cadastro.
-- * `empresas` é completada a partir de `ativos` (um empresa por CNPJ
--   distinto; nome do cadastro quando houver, senão a raiz) e
--   `empresa_ativos` é completada para os 157 tickers. Tickers sem CNPJ
--   (só o HSRE11) ganham uma empresa provisória pela raiz (sem CNPJ,
--   situacao='pendente'), a ser confirmada quando o CNPJ chegar.
--
-- Fluxo de captura do CNPJ para uma ação nova (documentado também em
-- services/empresas.py): a ação é descoberta (auto-add do Radar, garimpo
-- da noturna, importar 02:00, Oportunidades ou adição manual) -> Plano A:
-- busca a empresa dentro do sistema (cadastro local, depois o irmão de
-- mesma raiz) -> Plano B (automático): busca isolada do CNPJ na FCA da
-- CVM (mesma fonte do sync semanal, filtrada para um só ticker) ->
-- contenção: vínculo provisório pela raiz; quando o CNPJ chegar (sync
-- CVM semanal, sábado 09:00, fonte oficial CVM, ou backfill), confirma
-- o vínculo pelo CNPJ. O Brapi NÃO é fonte de CNPJ (a lista não o
-- devolve); as fontes oficiais são o cadastro (alimentado pelo sync
-- CVM), o sync CVM semanal e a busca isolada na FCA.
--
-- Valor total da empresa e quantidade de acionistas (dados da EMPRESA):
-- `empresas.valor_mercado_total` guarda o total UMA vez (soma do valor
-- de cada classe: preço x ações da classe); cada ticker guarda só o
-- valor da sua classe e herda o total. O backfill usa o valor que já
-- existe (a fonte já reporta o total da companhia por ticker, então
-- MAX por empresa é o total — nunca somar os tickers). A quantidade de
-- acionistas (`empresas.qtd_acionistas`) é dado da empresa, nunca soma
-- por ticker; nenhuma fonte do sistema a traz hoje, então fica NULL.
--
-- Noturna cobre o sistema inteiro: a persistência EOD
-- (`modules/eod_snapshots`) completa os tickers de `ativos` fora da
-- planilha com o fechamento do dia (de `mercado_cotacoes_eod`), então
-- a checagem de cobertura (que já espera todos os `ativos`) passa a
-- cobrir 122/122 ações e 35/35 FIIs. O rodízio do garimpo continua
-- lendo a planilha (ele escreve os indicadores nas linhas dela).
--
-- Idempotente: uma segunda execução não altera nada (todas as inserções
-- usam ON CONFLICT DO NOTHING / NOT EXISTS e as atualizações só tocam
-- linhas ainda sem valor). Não apaga nenhum ticker nem nenhum documento.
-- Observação: o runner aplica o arquivo com `exec_driver_sql`, que envia
-- o SQL cru ao psycopg — por isso nenhum curinga de LIKE aparece neste
-- arquivo (o psycopg lê até os comentários procurando placeholder). Não
-- use o caractere de porcentagem aqui.

-- 1. Raiz provisória em `empresas`.
ALTER TABLE empresas ADD COLUMN IF NOT EXISTS raiz VARCHAR(10);
CREATE INDEX IF NOT EXISTS ix_empresas_raiz ON empresas(raiz);

-- 2. Auditoria de entrada em `ativos` (linhas antigas ficam NULL).
ALTER TABLE ativos ADD COLUMN IF NOT EXISTS criado_em TIMESTAMPTZ;
ALTER TABLE ativos ADD COLUMN IF NOT EXISTS fonte VARCHAR(50);

-- 3. Empresa do documento em `documentos_qualitativos`.
ALTER TABLE documentos_qualitativos
    ADD COLUMN IF NOT EXISTS empresa_id INTEGER
    REFERENCES empresas(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_documentos_empresa_id
    ON documentos_qualitativos(empresa_id);

-- 4. O CNPJ deixa de ser único por ticker (agora é único por empresa).
ALTER TABLE ativos DROP CONSTRAINT IF EXISTS ativos_cnpj_key;

-- 5. Normalizar os CNPJs existentes para só dígitos. Marcadores
-- PENDENTE-<TICKER> são pulados aqui (o passo 6 os resolve pelo
-- cadastro); normalizar um marcador o corromperia para só os dígitos
-- do ticker.
UPDATE ativos
SET cnpj = regexp_replace(cnpj, '[^0-9]', '', 'g')
WHERE cnpj IS NOT NULL AND cnpj ~ '[^0-9]'
  AND left(cnpj, 9) <> 'PENDENTE-';

-- 6. Preencher os 9 CNPJs NULL e os marcadores PENDENTE-<TICKER> a
-- partir do cadastro (o HSRE11 não está no cadastro e continua NULL
-- de propósito).
UPDATE ativos a
SET cnpj = regexp_replace(c.cnpj, '[^0-9]', '', 'g')
FROM cadastro_cnpj_acoes c
WHERE a.ticker = c.ticker
  AND (a.cnpj IS NULL OR a.cnpj = 'PENDENTE-' || a.ticker);

-- 7. Preencher a raiz nas empresas que já existem (pelo CNPJ).
UPDATE empresas e
SET raiz = sub.raiz
FROM (
    SELECT regexp_replace(a.cnpj, '[^0-9]', '', 'g') AS cnpj,
           MIN(substr(a.ticker, 1, 4)) AS raiz
    FROM ativos a
    WHERE a.cnpj IS NOT NULL
    GROUP BY 1
) sub
WHERE e.cnpj = sub.cnpj AND e.raiz IS NULL;

-- 8. Criar as empresas que faltam (um empresa por CNPJ distinto de
-- `ativos` que ainda não está em `empresas`; nome do cadastro, senão a
-- raiz, com situacao='pendente' quando não há nome).
INSERT INTO empresas (cnpj, nome, raiz, fonte, situacao, criado_em, atualizado_em)
SELECT sub.cnpj,
       COALESCE(sub.nome, sub.raiz),
       sub.raiz,
       'MIGRACAO_0039',
       CASE WHEN sub.nome IS NULL THEN 'pendente' ELSE 'confirmada' END,
       NOW(), NOW()
FROM (
    SELECT regexp_replace(a.cnpj, '[^0-9]', '', 'g') AS cnpj,
           MIN(substr(a.ticker, 1, 4)) AS raiz,
           MIN(COALESCE(cad.nome_emissor, cfi.nome_oficial)) AS nome
    FROM ativos a
    LEFT JOIN cadastro_cnpj_acoes cad ON cad.ticker = a.ticker
    LEFT JOIN cadastro_cnpj_fiis cfi ON cfi.ticker = a.ticker
    WHERE a.cnpj IS NOT NULL
    GROUP BY 1
) sub
WHERE NOT EXISTS (SELECT 1 FROM empresas e WHERE e.cnpj = sub.cnpj)
ON CONFLICT (cnpj) DO NOTHING;

-- 9. Empresa provisória (sem CNPJ) para os tickers que continuam sem
-- CNPJ (só o HSRE11), um por raiz, só se a raiz ainda não tiver empresa.
INSERT INTO empresas (cnpj, nome, raiz, fonte, situacao, criado_em, atualizado_em)
SELECT NULL, r.raiz, r.raiz, 'MIGRACAO_0039', 'pendente', NOW(), NOW()
FROM (
    SELECT DISTINCT substr(ticker, 1, 4) AS raiz
    FROM ativos
    WHERE cnpj IS NULL
) r
WHERE NOT EXISTS (SELECT 1 FROM empresas e WHERE e.raiz = r.raiz);

-- 10. Vincular todos os tickers com CNPJ à sua empresa (pelo CNPJ).
INSERT INTO empresa_ativos (empresa_id, ativo_id, fonte, evidencia, criado_em)
SELECT e.id, a.id, 'MIGRACAO_0039',
       'vínculo ticker→empresa (migração 0039)', NOW()
FROM ativos a
JOIN empresas e
  ON e.cnpj = regexp_replace(a.cnpj, '[^0-9]', '', 'g')
WHERE a.cnpj IS NOT NULL
ON CONFLICT DO NOTHING;

-- 11. Vincular os tickers sem CNPJ à empresa pela raiz (provisório).
INSERT INTO empresa_ativos (empresa_id, ativo_id, fonte, evidencia, criado_em)
SELECT e.id, a.id, 'MIGRACAO_0039',
       'vínculo provisório pela raiz (migração 0039)', NOW()
FROM ativos a
JOIN empresas e ON e.raiz = substr(a.ticker, 1, 4)
WHERE a.cnpj IS NULL
ON CONFLICT DO NOTHING;

-- 12. Associar os documentos existentes à empresa do seu ativo.
UPDATE documentos_qualitativos d
SET empresa_id = ea.empresa_id
FROM empresa_ativos ea
WHERE d.ativo_id = ea.ativo_id AND d.empresa_id IS NULL;

-- 13. Índice único em `empresas.raiz`, só se os dados permitirem
-- (cada raiz deve apontar para no máximo uma empresa).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM empresas
        WHERE raiz IS NOT NULL
        GROUP BY raiz HAVING COUNT(*) > 1
    ) THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uix_empresas_raiz ON empresas(raiz);
    END IF;
END $$;

-- 14. Valor total da empresa e quantidade de acionistas em `empresas`.
-- O total é dado da empresa (soma das classes) e fica uma vez só aqui.
-- O backfill usa o valor que já existe: a fonte (Brapi e Yahoo) já
-- reporta o total da companhia por ticker, então MAX por empresa é o
-- total — nunca somar os tickers, dobraria a empresa. Primeiro o
-- catálogo de descritivos; para ações sem valor no catálogo, o snapshot
-- mais recente. A quantidade de acionistas não tem fonte no sistema
-- hoje e fica NULL (sem inventar dado; nunca somar por ticker).
-- O total de ações (`qtd_acoes_total`) também fica NULL no backfill:
-- nenhuma fonte do sistema o traz hoje (a coluna E da planilha é
-- legada e fica vazia). Verificado em 10/12/2026: o "Nro. Ações" do
-- Fundamentus é o TOTAL da empresa, igual para ON e PN (PETR3 e PETR4
-- mostram 12.888.700.000), e o "Valor de mercado" do Fundamentus é
-- preço do ticker x total de ações (PETR3 R$ 600,099 bi, PETR4
-- R$ 530,758 bi) — não é o valor real da classe nem o total verdadeiro
-- da empresa. O total verdadeiro é (preço ON x ações ON) + (preço PN x
-- ações PN); a quantidade por classe está na estrutura de capital da
-- CVM (ITR/DFP, "Composição do Capital Social", ou Formulário de
-- Referência) e a extração dela é follow-up — sem ela, o total da
-- empresa continua sendo o número do Fundamentus/Brapi, não a soma
-- real das classes.
ALTER TABLE empresas ADD COLUMN IF NOT EXISTS valor_mercado_total NUMERIC(28,2);
ALTER TABLE empresas ADD COLUMN IF NOT EXISTS qtd_acoes_total BIGINT;
ALTER TABLE empresas ADD COLUMN IF NOT EXISTS qtd_acionistas INTEGER;

UPDATE empresas e
SET valor_mercado_total = sub.total
FROM (
    SELECT ea.empresa_id AS empresa_id, MAX(c.valor_mercado) AS total
    FROM empresa_ativos ea
    JOIN ativos a ON a.id = ea.ativo_id
    JOIN catalogo_acoes_fiis c ON c.ticker = a.ticker
    WHERE c.valor_mercado IS NOT NULL
    GROUP BY 1
) sub
WHERE e.id = sub.empresa_id AND e.valor_mercado_total IS NULL;

UPDATE empresas e
SET valor_mercado_total = sub.total
FROM (
    SELECT ea.empresa_id AS empresa_id, MAX(s.valor_mercado) AS total
    FROM empresa_ativos ea
    JOIN (
        SELECT DISTINCT ON (ativo_id) ativo_id, valor_mercado
        FROM snapshots_acoes
        WHERE valor_mercado IS NOT NULL
        ORDER BY ativo_id, data_referencia DESC
    ) s ON s.ativo_id = ea.ativo_id
    GROUP BY 1
) sub
WHERE e.id = sub.empresa_id AND e.valor_mercado_total IS NULL;

-- Retry de documentos em erro (item 11 do espaço).
-- A rotina de pendentes só seleciona PENDENTE/PENDENTE_ACAO: quem cai em
-- ERRO_DOWNLOAD/ERRO_DRIVE virava estado final e nenhum job voltava a
-- tentar (auditoria de 08/12/2026: 20 de 100 documentos em ERRO_DOWNLOAD,
-- 56% sem processamento completo). O job de retry repõe o documento na
-- fila normal no máximo 1 vez por dia e no máximo 3 vezes no total; as
-- colunas abaixo guardam essa contagem. Sem elas, o retry não sabe
-- quantas vezes já tentou nem quando foi a última tentativa.
ALTER TABLE documentos_qualitativos
    ADD COLUMN IF NOT EXISTS tentativas_retry INTEGER NOT NULL DEFAULT 0;

ALTER TABLE documentos_qualitativos
    ADD COLUMN IF NOT EXISTS ultimo_retry_em TIMESTAMP;

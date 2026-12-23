-- Aplicar antes de atualizar os processos. Datas desconhecidas ficam nulas.
ALTER TABLE documentos_qualitativos
    ADD COLUMN IF NOT EXISTS data_referencia date,
    ADD COLUMN IF NOT EXISTS data_entrega date,
    ADD COLUMN IF NOT EXISTS descoberto_em timestamptz,
    ADD COLUMN IF NOT EXISTS drive_criado_em timestamptz,
    ADD COLUMN IF NOT EXISTS entregue_em timestamptz;

-- O coletor antigo guardava a competência da FNET, não a publicação.
UPDATE documentos_qualitativos SET data_referencia = data_publicacao
WHERE id_b3 IS NOT NULL AND data_referencia IS NULL AND descoberto_em IS NULL;

CREATE INDEX IF NOT EXISTS ix_documentos_fila_descoberta
    ON documentos_qualitativos (status_processamento, descoberto_em);

-- Datas de observação do indicador, não de publicação do relatório.
ALTER TABLE snapshots_fiis
    ADD COLUMN IF NOT EXISTS walt_observado_em date,
    ADD COLUMN IF NOT EXISTS alavancagem_observada_em date;

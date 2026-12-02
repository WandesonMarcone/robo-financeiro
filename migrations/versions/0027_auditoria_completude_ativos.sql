-- Auditoria de completude por ativo.
-- A tabela guarda o resultado da verificacao e a evidencia, sem substituir
-- os dados financeiros originais nem transformar inferencia da IA em fato.
CREATE TABLE IF NOT EXISTS auditorias_completude_ativos (
    id BIGSERIAL PRIMARY KEY,
    ticker VARCHAR(20) NOT NULL,
    classe VARCHAR(12) NOT NULL,
    status VARCHAR(20) NOT NULL,
    campos_obrigatorios JSONB NOT NULL DEFAULT '[]'::jsonb,
    campos_preenchidos JSONB NOT NULL DEFAULT '[]'::jsonb,
    campos_pendentes JSONB NOT NULL DEFAULT '[]'::jsonb,
    evidencias JSONB NOT NULL DEFAULT '[]'::jsonb,
    observacoes TEXT,
    revisao_ia_status VARCHAR(20) NOT NULL DEFAULT 'NAO_SOLICITADA',
    revisao_ia_resultado JSONB,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_auditoria_completude_classe
        CHECK (classe IN ('ACAO', 'FII', 'ETF', 'BDR')),
    CONSTRAINT ck_auditoria_completude_status
        CHECK (status IN ('COMPLETO', 'PARCIAL', 'SEM_DADOS', 'REVISAR')),
    CONSTRAINT ck_auditoria_ia_status
        CHECK (revisao_ia_status IN ('NAO_SOLICITADA', 'PENDENTE', 'CONCLUIDA', 'ERRO'))
);

CREATE INDEX IF NOT EXISTS idx_auditoria_completude_ativo
    ON auditorias_completude_ativos (ticker, classe, atualizado_em DESC);
CREATE INDEX IF NOT EXISTS idx_auditoria_completude_pendencias
    ON auditorias_completude_ativos (status, atualizado_em DESC);

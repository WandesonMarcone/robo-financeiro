-- Perguntas de classificação de FII enviadas ao administrador no Telegram.
--
-- A linha PENDENTE é a trava anti-duplicidade: enquanto ela existir, a
-- rotina diária não envia outra pergunta para o mesmo ticker (sem lembrete
-- automático). Se o FII for classificado por outra via, a rotina encerra a
-- pergunta; se o administrador responder pelos botões, a decisão vira
-- sobreposição manual bloqueada + evidência (services/pergunta_classificacao_fii.py).
CREATE TABLE IF NOT EXISTS perguntas_classificacao_fii (
    id BIGSERIAL PRIMARY KEY,
    ativo_id INTEGER REFERENCES ativos(id) ON DELETE SET NULL,
    ticker VARCHAR(20) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDENTE'
        CHECK (status IN ('PENDENTE', 'FALHA_ENVIO', 'RESPONDIDA', 'ENCERRADA')),
    chat_id VARCHAR(40),
    message_id BIGINT,
    contexto JSONB NOT NULL DEFAULT '{}'::jsonb,
    tentativas_envio INTEGER NOT NULL DEFAULT 0,
    resposta_tipo VARCHAR(40),
    resposta_segmento VARCHAR(160),
    criado_em TIMESTAMP NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMP NOT NULL DEFAULT NOW(),
    enviado_em TIMESTAMP,
    respondido_em TIMESTAMP,
    encerrado_em TIMESTAMP
);

-- No máximo uma pergunta pendente por ticker, mesmo com rodadas concorrentes.
CREATE UNIQUE INDEX IF NOT EXISTS uq_perguntas_classificacao_fii_pendente
    ON perguntas_classificacao_fii (upper(ticker))
    WHERE status = 'PENDENTE';

CREATE INDEX IF NOT EXISTS idx_perguntas_classificacao_fii_status
    ON perguntas_classificacao_fii (status, criado_em DESC);

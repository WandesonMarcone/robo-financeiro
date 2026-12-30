-- Outbox intradiário independente de preços/rankings EOD.
-- Primeira observação validada por papel, pregão, direção e limiar.
-- Não altera tabelas históricas; não é executada no boot.
CREATE TABLE IF NOT EXISTS radar_intradiario_movimentos (
    chave VARCHAR(120) PRIMARY KEY,
    ticker VARCHAR(20) NOT NULL,
    classe VARCHAR(20) NOT NULL,
    data_sessao DATE NOT NULL,
    observado_em TIMESTAMPTZ NOT NULL,
    cotado_em TIMESTAMPTZ NOT NULL,
    data_anterior DATE NOT NULL,
    fechamento_anterior NUMERIC(20,8) NOT NULL CHECK (fechamento_anterior > 0),
    fonte_fechamento VARCHAR(60) NOT NULL,
    preco NUMERIC(20,8) NOT NULL CHECK (preco > 0),
    variacao_percentual NUMERIC(12,6) NOT NULL,
    direcao VARCHAR(10) NOT NULL CHECK (direcao IN ('alta','queda')),
    limite NUMERIC(5,2) NOT NULL CHECK (limite BETWEEN 0.50 AND 100),
    fonte VARCHAR(60) NOT NULL,
    status_evento_corporativo VARCHAR(80) NOT NULL,
    status_entrega VARCHAR(20) NOT NULL DEFAULT 'PENDENTE'
        CHECK (status_entrega IN ('PENDENTE','EM_ENVIO','ENVIADO','FALHA','INCERTO')),
    tentativas INTEGER NOT NULL DEFAULT 0 CHECK (tentativas BETWEEN 0 AND 1),
    contexto_json TEXT,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    entregue_em TIMESTAMPTZ,
    UNIQUE (data_sessao,classe,ticker,direcao,limite),
    CHECK (classe IN ('ACAO','FII','ETF','BDR')),
    CHECK (data_anterior < data_sessao),
    CHECK (observado_em >= cotado_em),
    CHECK ((direcao='queda' AND variacao_percentual <= -limite)
        OR (direcao='alta' AND variacao_percentual >= limite))
);

CREATE INDEX IF NOT EXISTS idx_radar_intradiario_entrega
    ON radar_intradiario_movimentos (status_entrega,data_sessao);

-- Cadastro oficial de CNPJ por ticker de FII.
-- A tabela permite aliases históricos com o mesmo CNPJ quando um fundo
-- troca de ticker, sem violar a unicidade legada de ativos.cnpj.
CREATE TABLE IF NOT EXISTS cadastro_cnpj_fiis (
    ticker VARCHAR(20) PRIMARY KEY,
    cnpj VARCHAR(14) NOT NULL,
    nome_oficial TEXT,
    fonte TEXT NOT NULL,
    referencia_fonte TEXT,
    validado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_cadastro_cnpj_fiis_cnpj
    ON cadastro_cnpj_fiis(cnpj);

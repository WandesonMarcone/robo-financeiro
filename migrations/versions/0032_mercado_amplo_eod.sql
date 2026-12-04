-- Mercado amplo separado do catálogo e dos snapshots da carteira.
CREATE TABLE IF NOT EXISTS mercado_universo_eod (
    data_referencia DATE NOT NULL,
    classe VARCHAR(8) NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    fonte VARCHAR(100) NOT NULL,
    PRIMARY KEY (data_referencia, classe, ticker)
);
CREATE TABLE IF NOT EXISTS mercado_cotacoes_eod (
    data_referencia DATE NOT NULL,
    classe VARCHAR(8) NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    fechamento NUMERIC(24,8) NOT NULL CHECK (fechamento > 0),
    variacao_dia NUMERIC(12,6) NOT NULL CHECK (variacao_dia > -100),
    volume_financeiro_estimado NUMERIC(24,2) NOT NULL CHECK (volume_financeiro_estimado >= 0),
    fonte VARCHAR(100) NOT NULL,
    PRIMARY KEY (data_referencia, classe, ticker),
    FOREIGN KEY (data_referencia, classe, ticker)
      REFERENCES mercado_universo_eod (data_referencia, classe, ticker)
);
CREATE INDEX IF NOT EXISTS ix_mercado_cotacoes_ticker
  ON mercado_cotacoes_eod (classe, ticker, data_referencia DESC);
CREATE TABLE IF NOT EXISTS mercado_cargas_eod (
    data_referencia DATE PRIMARY KEY,
    fonte VARCHAR(100) NOT NULL,
    instrumentos INTEGER NOT NULL,
    cotacoes INTEGER NOT NULL,
    recebido_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS mercado_consultas_brapi (
    dia DATE PRIMARY KEY,
    tentativas INTEGER NOT NULL DEFAULT 0 CHECK (tentativas BETWEEN 0 AND 2)
);

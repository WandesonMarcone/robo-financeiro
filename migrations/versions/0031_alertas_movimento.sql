-- Registro separado dos alertas legados; sem alterar dados existentes.
CREATE TABLE IF NOT EXISTS alertas_movimento_mercado (
  chave TEXT PRIMARY KEY,
  ticker VARCHAR(20) NOT NULL,
  classe VARCHAR(8) NOT NULL,
  periodo VARCHAR(8) NOT NULL,
  direcao VARCHAR(8) NOT NULL,
  data_referencia DATE NOT NULL,
  data_anterior DATE NOT NULL,
  preco_anterior NUMERIC(24,8) NOT NULL,
  preco_atual NUMERIC(24,8) NOT NULL,
  variacao_percentual NUMERIC(12,4) NOT NULL,
  extraordinario BOOLEAN NOT NULL DEFAULT FALSE,
  fonte VARCHAR(80) NOT NULL,
  criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_alertas_movimento_referencia
  ON alertas_movimento_mercado (data_referencia DESC, classe, periodo);
CREATE TABLE IF NOT EXISTS entregas_alertas_movimento (
  chave TEXT NOT NULL REFERENCES alertas_movimento_mercado(chave),
  destinatario VARCHAR(64) NOT NULL,
  status VARCHAR(12) NOT NULL DEFAULT 'PENDENTE',
  tentativas INTEGER NOT NULL DEFAULT 0,
  ultimo_erro VARCHAR(120),
  enviado_em TIMESTAMPTZ,
  PRIMARY KEY (chave, destinatario)
);

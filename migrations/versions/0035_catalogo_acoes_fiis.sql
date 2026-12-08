-- Catálogo de descritivos de ações e FIIs na primeira captura do Radar.
-- A lista da Brapi já traz nome/setor/categoria/valor de mercado e o
-- importar grava aqui UMA VEZ (ON CONFLICT DO NOTHING), na primeira vez
-- que vê o ativo. Não havia lugar adequado no Neon: `ativos` exige CNPJ
-- (que a lista não traz) e não tem colunas de nome/setor; a planilha
-- BD_Acoes/BD_FIIs é reescrita todo dia pela noturna a partir do
-- Fundamentus. O Tipo do FII (papel/tijolo) NÃO entra aqui: ele não sai
-- da lista Brapi e continua sendo responsabilidade do mapeamento do
-- Fundamentus na noturna.
CREATE TABLE IF NOT EXISTS catalogo_acoes_fiis (
    ticker VARCHAR(20) PRIMARY KEY,
    classe VARCHAR(8) NOT NULL CHECK (classe IN ('ACAO', 'FII')),
    nome VARCHAR(240),
    setor VARCHAR(160),
    subsetor VARCHAR(160),
    valor_mercado NUMERIC(28,2),
    fonte_cadastro VARCHAR(100) NOT NULL,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

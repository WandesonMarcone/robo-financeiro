-- Guarda no cadastro de ETFs/BDRs os dados que as fontes já entregam:
-- setor, categoria (subsetor), país e valor de mercado. Antes só o nome
-- era persistido — e ele vinha da lista da Brapi, que na maioria das
-- vezes é o próprio ticker (ex.: NVDC34). Com as colunas, o cadastro já
-- nasce completo e o alerta não precisa resolver nada na hora.
ALTER TABLE instrumentos_internacionais
    ADD COLUMN IF NOT EXISTS setor VARCHAR(160),
    ADD COLUMN IF NOT EXISTS subsetor VARCHAR(160),
    ADD COLUMN IF NOT EXISTS pais VARCHAR(80),
    ADD COLUMN IF NOT EXISTS valor_mercado NUMERIC(28,2);

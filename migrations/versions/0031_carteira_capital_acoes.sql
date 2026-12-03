-- Somente capital oficial reconciliado para a Carteira. A ausência de classe
-- identificada permanece NULL e não se divide o total entre tickers por estimativa.
CREATE OR REPLACE VIEW carteira_api.capital_acoes AS
SELECT c.ticker,
       NULLIF(cap.classes -> c.ticker ->> 'emitidas', '')::bigint AS ticker_shares,
       cap.emitidas AS company_shares,
       cap.referencia AS reference_date,
       cap.qualidade AS status,
       cap.fonte AS source
FROM public.cadastro_cnpj_acoes c
LEFT JOIN LATERAL (
    SELECT emitidas, referencia, qualidade, fonte, classes
    FROM public.capital_social_emissores
    WHERE cnpj = c.cnpj AND qualidade IN ('CONCILIADO_OFICIAL', 'CVM_OFICIAL_TOTAL')
    ORDER BY referencia DESC, atualizado_em DESC LIMIT 1
) cap ON TRUE;

GRANT SELECT ON carteira_api.capital_acoes TO authenticated;

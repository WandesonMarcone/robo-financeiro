-- A Carteira lê somente relatórios oficiais FNET cujo PDF foi extraído e salvo.
-- A extração de métricas por IA não é publicada sem revisão de evidência.
CREATE OR REPLACE VIEW carteira_api.gerenciais_fiis AS
SELECT DISTINCT ON (a.ticker)
       a.ticker,
       d.id_b3 AS documento_id_b3,
       d.data_publicacao AS referencia,
       d.data_atualizacao AS processado_em,
       'https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=' || d.id_b3 AS link_oficial
FROM public.documentos_qualitativos d
JOIN public.ativos a ON a.id = d.ativo_id
WHERE a.tipo::text = 'FII'
  AND d.tipo_documento = 'Relatorio Gerencial'
  AND d.status_processamento = 'SALVO_DRIVE'
  AND d.id_b3 ~ '^[0-9]+$'
  AND d.texto_extraido IS NOT NULL
ORDER BY a.ticker, d.data_publicacao DESC NULLS LAST, d.id DESC;
GRANT SELECT ON carteira_api.gerenciais_fiis TO authenticated;

-- Identidade de FIIs após trocas oficiais de código de negociação.
-- Aplicar ANTES da nova coleta; não excluir nem renomear IDs históricos.
-- CVBI11 -> PCIP11, FNET 993716 (24/09/2025), CNPJ 28.729.197/0001-13.
-- HSRE11 -> BTRU11, FNET 1260543 (27/07/2026), CNPJ 08.098.114/0001-28.
-- O cadastro anterior de CVBI11 por nome era de outro CNPJ; a evidência
-- oficial corrige o cadastro. Divergência de identidade no próprio ativo
-- ou na empresa já confirmada aborta a transação em vez de fundir fundos.
DO $$
DECLARE
    troca record;
    codigo text;
    ativo_id_atual int;
    empresa_id_certa int;
BEGIN
    FOR troca IN
        SELECT * FROM (VALUES
            ('CVBI11','PCIP11','28729197000113',
             'PATRIA CRÉDITO IMOBILIÁRIO ÍNDICE DE PREÇOS FII','CRI',
             'https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=993716'),
            ('HSRE11','BTRU11','08098114000128',
             'BTG PACTUAL RENDA URBANA FII','Renda Urbana',
             'https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=1260543')
        ) AS t(antigo,novo,cnpj,nome,setor,evidencia)
    LOOP
        -- Não incluir um fundo que nunca esteve no universo.
        IF NOT EXISTS (SELECT 1 FROM ativos WHERE ticker IN (troca.antigo, troca.novo)) THEN
            CONTINUE;
        END IF;
        IF EXISTS (
            SELECT 1 FROM ativos a
            WHERE a.ticker IN (troca.antigo, troca.novo)
              AND (a.tipo::text <> 'FII' OR
                   (a.cnpj IS NOT NULL AND a.cnpj <> 'PENDENTE-' || a.ticker
                    AND regexp_replace(a.cnpj, '[^0-9]', '', 'g') <> troca.cnpj))
        ) THEN
            RAISE EXCEPTION USING MESSAGE = 'CNPJ ou classe divergente para ' || troca.antigo || ' / ' || troca.novo;
        END IF;
        IF EXISTS (
            SELECT 1 FROM empresa_ativos ea
            JOIN ativos a ON a.id=ea.ativo_id
            JOIN empresas e ON e.id=ea.empresa_id
            WHERE a.ticker IN (troca.antigo, troca.novo)
              AND e.cnpj IS NOT NULL AND regexp_replace(e.cnpj,'[^0-9]','','g') <> troca.cnpj
        ) THEN
            RAISE EXCEPTION USING MESSAGE = 'Vínculo de empresa divergente para ' || troca.antigo || ' / ' || troca.novo;
        END IF;
        IF EXISTS (
            SELECT 1 FROM ativos_catalogo c
            WHERE c.ticker = troca.novo AND (c.tipo <> 'FII' OR
                 (c.cnpj IS NOT NULL AND regexp_replace(c.cnpj,'[^0-9]','','g') <> troca.cnpj))
        ) THEN
            RAISE EXCEPTION USING MESSAGE = 'Catálogo divergente para ' || troca.novo;
        END IF;
        INSERT INTO empresas (cnpj,nome,raiz,fonte,situacao,evidencia,criado_em,atualizado_em)
        VALUES (troca.cnpj,troca.nome,substr(troca.novo,1,4),'FNET_B3','confirmada',troca.evidencia,NOW(),NOW())
        ON CONFLICT (cnpj) DO NOTHING;
        SELECT id INTO STRICT empresa_id_certa FROM empresas WHERE cnpj=troca.cnpj;
        INSERT INTO ativos (ticker,tipo,cnpj,criado_em,fonte)
        VALUES (troca.novo,'FII',troca.cnpj,NOW(),'FNET_B3')
        ON CONFLICT (ticker) DO NOTHING;

        FOREACH codigo IN ARRAY ARRAY[troca.antigo, troca.novo]
        LOOP
            SELECT id INTO ativo_id_atual FROM ativos WHERE ticker=codigo;
            IF ativo_id_atual IS NULL THEN
                CONTINUE;
            END IF;
            UPDATE ativos SET cnpj=troca.cnpj WHERE id=ativo_id_atual
              AND cnpj IS DISTINCT FROM troca.cnpj;
            INSERT INTO cadastro_cnpj_fiis (ticker,cnpj,nome_oficial,fonte,referencia_fonte)
            VALUES (codigo,troca.cnpj,troca.nome,'FNET_B3',troca.evidencia)
            ON CONFLICT (ticker) DO UPDATE SET cnpj=EXCLUDED.cnpj,
                nome_oficial=EXCLUDED.nome_oficial,fonte=EXCLUDED.fonte,
                referencia_fonte=EXCLUDED.referencia_fonte,validado_em=NOW()
            WHERE cadastro_cnpj_fiis.cnpj IS DISTINCT FROM EXCLUDED.cnpj
               OR cadastro_cnpj_fiis.referencia_fonte IS DISTINCT FROM EXCLUDED.referencia_fonte;
            -- Remapeia apenas vínculo provisório ou ausente, sem excluir
            -- a empresa provisória, documentos ou dados financeiros.
            INSERT INTO empresa_ativos (empresa_id,ativo_id,fonte,evidencia,criado_em)
            VALUES (empresa_id_certa,ativo_id_atual,'FNET_B3',troca.evidencia,NOW())
            ON CONFLICT (ativo_id) DO UPDATE SET empresa_id=EXCLUDED.empresa_id,
                fonte=EXCLUDED.fonte,evidencia=EXCLUDED.evidencia
            WHERE empresa_ativos.empresa_id IS DISTINCT FROM EXCLUDED.empresa_id;
            -- IDs e protocolos dos documentos permanecem; apenas a chave
            -- empresarial nula/provisória acompanha a identidade comprovada.
            UPDATE documentos_qualitativos d SET empresa_id=empresa_id_certa
            WHERE d.ativo_id=ativo_id_atual
              AND (d.empresa_id IS NULL OR EXISTS (
                    SELECT 1 FROM empresas e WHERE e.id=d.empresa_id AND e.cnpj IS NULL
              ));
        END LOOP;
        INSERT INTO ativos_catalogo (ticker,tipo,cnpj,nome_emissor,setor,fonte,data_atualizacao)
        VALUES (troca.novo,'FII',troca.cnpj,troca.nome,troca.setor,'FNET_B3',NOW())
        ON CONFLICT (ticker) DO UPDATE SET
            cnpj=COALESCE(ativos_catalogo.cnpj,EXCLUDED.cnpj),
            nome_emissor=COALESCE(ativos_catalogo.nome_emissor,EXCLUDED.nome_emissor),
            setor=COALESCE(ativos_catalogo.setor,EXCLUDED.setor)
        WHERE ativos_catalogo.cnpj IS NULL OR ativos_catalogo.nome_emissor IS NULL
           OR ativos_catalogo.setor IS NULL;
    END LOOP;
END $$;

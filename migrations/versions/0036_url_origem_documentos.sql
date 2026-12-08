-- Guarda o link original do documento de ação antes do upload para o Drive.
-- O coletor de ações deduplicava por `url_pdf == link`, mas o atualizador
-- sobrescreve `url_pdf` com o link do Drive depois de salvar: na coleta
-- seguinte o documento não era reconhecido e virava duplicata. A nova
-- coluna `url_origem` guarda o link da fonte e nunca é sobrescrita; a
-- deduplicação passa a comparar por ela (com fallback para `url_pdf`, que
-- cobre as linhas antigas ainda não processadas). O backfill abaixo
-- recupera o link original das linhas cujo `url_pdf` ainda não é um link
-- do Drive; as linhas já processadas perderam o link original (não há
-- como recuperá-lo) e ficam com `url_origem` NULL. As duplicatas que já
-- existem NÃO são apagadas por esta migration (limpeza à parte, fora
-- desta correção).
ALTER TABLE documentos_qualitativos
    ADD COLUMN IF NOT EXISTS url_origem VARCHAR(500);

UPDATE documentos_qualitativos
    SET url_origem = url_pdf
    WHERE url_origem IS NULL
      AND url_pdf IS NOT NULL
      AND url_pdf NOT LIKE '%drive.google.com%';

CREATE INDEX IF NOT EXISTS ix_documentos_url_origem
    ON documentos_qualitativos (url_origem);

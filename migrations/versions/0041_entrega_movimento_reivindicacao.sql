-- Reivindicação de entrega do Radar (anti-duplicação no Telegram).
--
-- A entrega passa a gravar status='ENVIANDO' + reivindicado_em ANTES de
-- enviar e só depois marca 'ENVIADA'. Se a execução parar entre o Telegram
-- aceitar a mensagem e a gravação de 'ENVIADA', a reexecução encontra
-- 'ENVIANDO' (que vence para 'INCERTA' após 15 minutos) e não reenvia —
-- antes encontrava 'PENDENTE' e duplicava. 'INCERTA' exige revisão manual:
-- conferir no Telegram e, se não chegou, reenfileirar com
--   UPDATE entregas_alertas_movimento
--   SET status='PENDENTE', reivindicado_em=NULL
--   WHERE status IN ('ENVIANDO','INCERTA') AND chave='<chave>';
-- se chegou, marcar status='ENVIADA'.
--
-- O código também cria a coluna de forma idempotente se esta migration
-- ainda não tiver sido aplicada, para não quebrar a entrega.
ALTER TABLE entregas_alertas_movimento
  ADD COLUMN IF NOT EXISTS reivindicado_em TIMESTAMPTZ;

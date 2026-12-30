# Trocas oficiais CVBI11 → PCIP11 e HSRE11 → BTRU11

A noturna de 29–30/12/2026 cobriu todas as ações, porém acusou 2 FIIs
atrasados. O Yahoo retornou 404 para ambos os símbolos que deixaram de
negociar. A taxonomia e as outras etapas seguiram; o auditor falhou
corretamente ao detectar ausência de atualização.

| Código histórico | Código vigente | A partir de | CNPJ | Evidência |
|---|---|---|---|---|
| CVBI11 | PCIP11 | 24/09/2025 | 28.729.197/0001-13 | [FNET 993716](https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=993716) |
| HSRE11 | BTRU11 | 27/07/2026 | 08.098.114/0001-28 | [FNET 1260543](https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=1260543) |

Em 30/12, BD_FIIs tinha CVBI11, HSRE11 e BTRU11, mas não PCIP11. No Neon,
PCIP11 aparecia no catálogo amplo, não em `ativos`; o CNPJ de
CVBI11 em `ativos` era o correto, mas o cadastro fuzzy por nome apontava
para outro CNPJ. HSRE11 estava sem CNPJ e vinculada à empresa provisória.

## Implantação (não executar automaticamente nesta PR)

1. Em branch de teste do Postgres, revisar e aplicar exclusivamente
   `0043_identidade_tickers_fiis.sql` pelo runner de migrations, primeiro em
   dry-run: `python -m scripts.aplicar_migrations --arquivo 0043_identidade_tickers_fiis --dry-run`.
   Após revisão, executar o runner sem `--dry-run` no ambiente autorizado.
   A migration preserva cada `ativos.id` existente, histórico de preços,
   snapshots, documentos e associa ambos os símbolos à empresa por CNPJ;
   cria PCIP11 se ausente. Divergências de CNPJ/classe confirmados abortam
   a transação.
2. Verificar que o CNPJ do cadastro de CVBI11/PCIP11 corresponde a
   28729197000113; HSRE11/BTRU11 corresponde a 08098114000128; o existente
   BTRU11 mantém o mesmo ID. Nenhuma linha da planilha é apagada.
3. Após o código estar publicado e a migration aplicada no ambiente
   autorizado, a próxima noturna seleciona PCIP11 e BTRU11 uma vez cada.
   Se PCIP11 não tiver linha, a coleta cria uma nova apenas quando uma
   cotação válida do próprio código chegar. Não reaproveita preço nem
   carimbo de CVBI11. A linha antiga permanece para consulta histórica.
   HSRE11 não é coletado nem gera segundo snapshot contemporâneo.
4. Confirmar o sucesso no auditor e no EOD. O auditor lista aliases
   históricos separadamente; caso PCIP11 ainda não tenha cotação, a auditoria
   deve falhar com PCIP11 ausente/atrasado, não ficar verde por omissão.
   Se a nova linha não for criada, verificar a resposta da fonte e o
   registro PCIP11 no Neon antes de repetir a coleta.

Para rollback do código, não apagar os registros históricos nem os novos
IDs que possam ter recebido dados. A migration não apaga tabelas; rever
eventual correção de vínculos por CNPJ separadamente. Cotações de datas
anteriores à troca continuam associadas ao código da época.

Os testes isolados cobrem data de vigência, deduplicação, ausência real de
cotação, destino da linha do sucessor, proteção de linhas históricas e
aplicação idempotente da migration em Postgres.

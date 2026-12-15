# Altas e quedas de ações e FIIs — brapi

O universo desta rotina vem de `/api/quote/list` para `stock`, `unit` e `fii`.
Tickers fracionários de ações (sufixo `F`) são descartados para não repetir
o mesmo ativo. ETFs e BDRs continuam fora da varredura ampla. O catálogo e a carteira não
são usados como filtro. A brapi não garante equivalência com todo instrumento
listado na B3: as contagens mínimas e a continuidade de 95% bloqueiam uma
carga evidentemente incompleta.

## Consumo e limites

- Um detalhe público de PETR4 e um detalhe autenticado de MXRF11 conferem a
  data do pregão e a consistência de preço e variação da lista.
- Três listas públicas, paginadas até duas páginas por subtipo: cinco chamadas
  no caso usual; máximo de sete chamadas públicas e uma autenticada por carga.
- Uma carga por pregão é persistida e não é consultada novamente se reexecutada.
  O contador (`mercado_consultas_brapi`) registra cada chamada autenticada,
  não o lote: a reserva é feita antes de cada tentativa, retentativas após
  429/5xx/rede incluídas, sob trava de concorrência, e nunca é devolvida —
  uma falha do provedor não prova que ele não contou a chamada, e uma falha
  nas listas públicas depois da autenticada não apaga a contagem. Falha
  antes da chamada autenticada (ex.: PETR4 pública) não consome cota.
  Há teto de duas chamadas autenticadas por dia e 60 no mês, mesmo após falha;
  atingido o teto, a tentativa seguinte é barrada antes de sair.
  No funcionamento normal, cerca de 20 a 23 chamadas autenticadas por mês
  são feitas. A quota de 1.000 requisições/mês é compartilhada com outros usos
  da mesma conta; acompanhe o consumo no painel da brapi.
- Requisições são sequenciais. Uma resposta incompleta, fonte antiga, sentinela
  divergente ou cobertura insuficiente interrompe a carga e nenhum alerta é
  enviado. Não se consulta cada ticker separadamente.

## Critérios

Os valores iniciais na Central são 4% diário e 8% semanal para ações; 3%
diário e 6% semanal para FIIs, tanto em altas quanto em quedas. Preço mínimo
R$ 1 e volume financeiro estimado mínimo R$ 100 mil também são ajustáveis.
Esse volume é `close × volume` da lista, não volume financeiro oficial; a
lista não fornece a quantidade de negócios nem a data individual da cotação.
As sentinelas verificam a data geral da coleta, e inconsistências da série
bruta suspendem o alerta individual. Uma mudança corporativa que preserve a
coerência da variação fornecida ainda requer auditoria humana.

O sistema registra **todos** os movimentos acima ou exatamente no limite que
passarem os filtros de preço e volume para auditoria. A entrega ao administrador
exige também aprovação na triagem de oportunidades existente: para ações, a
última `oportunidades_triagem` da fonte `TRIAGEM_MERCADO` nos sete dias anteriores
ao pregão; para FIIs, o último `snapshots_fiis` do mesmo intervalo, avaliado
por `eh_oportunidade_fii` com os limites de `config.FILTROS_FIXOS`. Os FIIs sem
P/VP, DY ou liquidez ficam sem avaliação; a vacância só entra se a fonte a
trouxer, como ocorre no filtro atual de oportunidades. A cobertura atual de
snapshots de FIIs é limitada: os sem avaliação não são enviados como bons
ativos. `triagem` nos logs mostra aprovados, reprovados e sem dados.
Mensagens administrativas são divididas para respeitar
o tamanho aceito pelo Telegram e não são reenviadas se a entrega foi
confirmada. A opção antiga de duas entradas no resumo aplica-se somente aos
alertas do catálogo, não a esta varredura ampla. O semanal exige quatro
pregões na mesma semana, para evitar conclusões com dados escassos; em
semana curta não haverá resumo amplo para os ativos sem cobertura.

## Implantação e validação

1. Aplicar as migrações `0031_alertas_movimento.sql` e
   `0032_mercado_amplo_eod.sql` no Neon; conferir estrutura e backup.
2. Confirmar `BRAPI_TOKEN`, `DATABASE_URL`, `TELEGRAM_BOT_TOKEN` e
   `TELEGRAM_ADMIN_ID` nos secrets do Actions. `MARKET_MIN_ACAO` e
   `MARKET_MIN_FII` podem sobrescrever os pisos 300 ações regulares e 250 FIIs,
   se auditados. O lote inicial de 03/12/2026 ainda contém fracionários;
   a continuidade posterior compara somente tickers regulares.
3. Validar, sem envio, as contagens atuais, o histórico e amostras com a
   fonte; verificar no painel da brapi a quota restante e o uso compartilhado.
4. Definir `MARKET_BRAPI_ENABLED=true` depois da homologação. Essa opção
   substitui a rotina anterior de alertas de ações e FIIs; ETFs e BDRs
   permanecem nos fluxos legados separados. A importação
   roda às 02h de Brasília depois de cada pregão e envia o diário; o semanal
   é enviado sábado às 09h. Feriados sem cotação nova falham sem alertar.

O uso da brapi está sujeito aos termos de uso e às limitações da fonte; a
entrega ampla aqui é restrita ao administrador.


Ações que ainda não têm triagem recente também usam uma única tabela pública do Fundamentus para P/L, P/VP, DY, ROE e liquidez. A rotina não consulta cada ticker e mantém sem avaliação qualquer registro incompleto.

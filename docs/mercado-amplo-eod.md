# Altas e quedas de ações e FIIs — brapi

O universo desta rotina vem de `/api/quote/list` para `stock`, `unit` e `fii`.
ETFs e BDRs continuam fora da varredura ampla. O catálogo e a carteira não
são usados como filtro. A brapi não garante equivalência com todo instrumento
listado na B3: as contagens mínimas e a continuidade de 95% bloqueiam uma
carga evidentemente incompleta.

## Consumo e limites

- Um detalhe público de PETR4 e um detalhe autenticado de MXRF11 conferem a
  data do pregão e a consistência de preço e variação da lista.
- Três listas públicas, paginadas até duas páginas por subtipo: cinco chamadas
  no caso usual; máximo de sete chamadas públicas e uma autenticada por carga.
- Uma carga por pregão é persistida e não é consultada novamente se reexecutada.
  Há teto de duas tentativas de carga por dia e 60 no mês, mesmo após falha.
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

O sistema registra **todos** os tickers acima ou exatamente no limite que
passarem os filtros. Mensagens administrativas são divididas para respeitar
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
   `MARKET_MIN_FII` podem sobrescrever os pisos 650 e 250, se auditados.
3. Validar, sem envio, as contagens atuais, o histórico e amostras com a
   fonte; verificar no painel da brapi a quota restante e o uso compartilhado.
4. Definir `MARKET_BRAPI_ENABLED=true` depois da homologação. Essa opção
   desliga a rotina anterior de alertas para evitar duplicações. A importação
   roda às 02h de Brasília depois de cada pregão e envia o diário; o semanal
   é enviado sábado às 09h. Feriados sem cotação nova falham sem alertar.

O uso da brapi está sujeito aos termos de uso e às limitações da fonte; a
entrega ampla aqui é restrita ao administrador.

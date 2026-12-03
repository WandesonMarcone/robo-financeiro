# Varredura de altas e quedas do mercado amplo

Este fluxo não usa o catálogo da carteira como universo. A fonte EOD deve
fornecer a lista completa de ações, FIIs, ETFs e BDRs elegíveis e os preços
de fechamento ajustados. Sem contrato e cobertura verificados, a automação
exibe "inativa" no Actions e não busca preços nem envia mensagens.

## Contrato do provedor

Uma URL HTTPS configurada em `MARKET_EOD_URL` entrega CSV UTF-8 com colunas:

`ticker,classe,data,fechamento,volume,negocios,ativo,ajustado`

- `classe`: ACAO, FII, ETF ou BDR. Uma linha por ticker/classe/pregão.
- `data`: data do pregão em YYYY-MM-DD. Valores em formato decimal com ponto.
- `ativo`: 1 se o ativo faz parte do universo elegível, 0 caso contrário.
- `ajustado`: 1 apenas se a série histórica do provedor estiver ajustada de
  modo consistente para desdobramentos/agrupamentos. Preços antigos precisam
  ser reaplicados quando houver ajuste retroativo; até lá, não envie alertas
  desse ativo para evitar movimentos artificiais.
- `volume`: financeiro negociado em BRL; `negocios`: quantidade de negócios.
  Ativo sem negociação pode ter volume e negócios iguais a zero, mas requer
  fechamento válido. Não se usa cotação intradiária.

Exemplo fictício:

```csv
ticker,classe,data,fechamento,volume,negocios,ativo,ajustado
AAA3,ACAO,2026-12-03,9.50,250000,40,1,1
FIIX11,FII,2026-12-03,100.00,0,0,1,1
```

`MARKET_EOD_URL` admite `{date}` no caminho ou query. O token opcional
`MARKET_EOD_TOKEN` é enviado em cabeçalho Bearer. Outros formatos/contratos
necessitam de um adaptador específico antes da ativação. Não aponte esta URL
para páginas do Hub público da B3, que vedam coleta automatizada.

## Ativação

1. Verificar licença para processamento automático, cobertura por classe,
   ajustes corporativos e direito de exibir dados derivados no Telegram.
2. Aplicar `0031_alertas_movimento.sql` e `0032_mercado_amplo_eod.sql`
   em uma cópia do Neon, testar carga e reversão e então aplicar em produção.
3. Configurar os secrets `MARKET_EOD_URL`, `MARKET_EOD_TOKEN`, `DATABASE_URL`,
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_ID`, e vars `MARKET_EOD_SOURCE`,
   `MARKET_MIN_ACAO`, `MARKET_MIN_FII`, `MARKET_MIN_ETF`, `MARKET_MIN_BDR`.
   Definir mínimos de acordo com o universo medido do provedor, nunca 1 em
   produção. `MARKET_EOD_LICENSE_CONFIRMED=true` é o último passo.
4. Importar pelo menos duas datas para ranking diário e duas semanas para
   ranking semanal; comparar contagens com o cadastro do provedor e amostras
   de fechamentos, liquidez e eventos corporativos.
5. Fazer uma execução sem destinatário, checar ranking e deduplicação,
   depois um envio de teste a um chat administrativo controlado.

O workflow roda às 02h de Brasília após o pregão e sábado às 09h para o
resumo semanal. O resumo é limitado a duas altas e duas quedas por classe.
Os filtros iniciais são R$ 1 de preço, R$ 100 mil de volume financeiro e 10
negócios; os dois últimos aceitam `MARKET_MIN_VOLUME` e `MARKET_MIN_TRADES`.
Os limites de variação e quantidade por direção vêm da configuração atual
da Central de Controle. O fluxo anterior de alertas é suspenso quando a fonte
ampla é habilitada para não duplicar notificações.

Critério de homologação: catálogo completo de cada classe, carga do dia
validada, sequência histórica suficiente, comparativo sem eventos artificiais,
ranking reprodutível e alertas deduplicados. A Carteira permanece com seu
próprio universo; distribuição a usuários exige vínculo seguro de Telegram.

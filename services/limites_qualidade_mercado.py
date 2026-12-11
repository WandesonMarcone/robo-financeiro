"""Pisos de qualidade por volume e preço para ETF/BDR — fonte única da verdade.

Os dois caminhos que usam estes valores importam daqui, nunca os
redefinem:

- o importar das 02:00 (``scripts/mercado_amplo_eod.py``, PR #165):
  só registra os descritivos de um ETF/BDR novo se ele passar no piso
  de liquidez e de preço;
- o Radar (``services/qualidade_mercado_amplo.py``, PR #166): só vira
  alerta o movimento de ETF/BDR que passar no mesmo piso;
- a descoberta automática (``services/descoberta_instrumentos.py``):
  só cadastra ETF/BDR novo que passar no piso pelo volume do dia, e
  nunca recadastra ticker já presente no Neon — ativo ou desativado
  (a linha desativada é a lápide do enxugamento dos 10+10).

Valores (decisão do usuário, 2026-12-10; não mudam aqui, só o local
onde vivem): volume financeiro médio diário dos últimos 5 pregões
>= R$ 10M (ETF) ou >= R$ 20M (BDR), e preço >= R$ 1,00. Distribuição
do último pregão com dados (2026-12-09, único dia de EOD para
ETF/BDR): ETFs com volume >= R$ 10M são 15 de 265; BDRs com volume
>= R$ 20M são 14 de 876. O 10º ETF mantido (GOLD11, ~R$ 33M/dia) e o
10º BDR mantido (TSLA34, ~R$ 66M/dia) passam com folga de ~3x.

Antes deste módulo os mesmos quatro nomes existiam duplicados nos
dois arquivos (comentário nas PRs #165/#166 já previa a dedup num
follow-up). Quem mudar um valor aqui muda nos dois caminhos ao mesmo
tempo; ``tests/test_limites_qualidade_mercado.py`` trava isso — ele
falha se os dois caminhos deixarem de apontar para estes objetos.
"""

VOLUME_MINIMO_ETF = 10_000_000
VOLUME_MINIMO_BDR = 20_000_000
PRECO_MINIMO_INSTRUMENTO = 1.0
JANELA_MEDIA_VOLUME_DIAS = 5

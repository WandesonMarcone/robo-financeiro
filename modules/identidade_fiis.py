"""Trocas de código de FIIs comprovadas por fatos relevantes da B3.

O código de negociação pode mudar sem mudar o CNPJ. As posições históricas
continuam com seus tickers/IDs originais; só o universo de coleta atual usa o
sucessor. Não confundir mudança de ticker com incorporação ou novo fundo.
"""
from datetime import date

# Antigo: (vigente, primeiro pregão com o novo código, CNPJ, nome, evidência).
TROCAS_FII = {
    "CVBI11": ("PCIP11", date(2025, 9, 24), "28729197000113",
               "PATRIA CRÉDITO IMOBILIÁRIO ÍNDICE DE PREÇOS FII",
               "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=993716"),
    "HSRE11": ("BTRU11", date(2026, 7, 27), "08098114000128",
               "BTG PACTUAL RENDA URBANA FII",
               "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=1260543"),
}


def ticker_vigente_fii(ticker, referencia=None):
    ticker = str(ticker or "").strip().upper()
    for antigo, troca in TROCAS_FII.items():
        novo, inicio = troca[:2]
        if ticker in (antigo, novo):
            return novo if (referencia or date.today()) >= inicio else antigo
    return ticker


def tickers_fiis_vigentes(tickers, referencia=None):
    """Deduplica pela identidade da troca oficial, mantendo a ordem."""
    return list(dict.fromkeys(
        ticker_vigente_fii(t, referencia) for t in tickers if str(t or "").strip()
    ))


def identidade_fii_verificada(ticker):
    """Identidade oficial de ambos os códigos; sobrepõe busca fuzzy por nome."""
    ticker = str(ticker or "").strip().upper()
    for antigo, troca in TROCAS_FII.items():
        if ticker in (antigo, troca[0]):
            return troca
    return None


def ativo_fii_por_cnpj(candidatos, cnpj, referencia=None):
    """Resolve exclusivamente o par de símbolos oficialmente comprovado.

    CNPJ desconhecido com múltiplos ativos continua ambíguo. Para histórico,
    escolhe o símbolo negociado na respectiva data, quando cadastrado.
    """
    candidatos = list(candidatos)
    if len(candidatos) <= 1:
        return candidatos[0] if candidatos else None
    for antigo, (novo, inicio, cnpj_fundo, _nome, _fonte) in TROCAS_FII.items():
        if str(cnpj) != cnpj_fundo:
            continue
        por_ticker = {str(a.ticker).strip().upper(): a for a in candidatos}
        if set(por_ticker) == {antigo, novo} and len(candidatos) == 2:
            escolhido = novo if (referencia or date.today()) >= inicio else antigo
            return por_ticker[escolhido]
    return None

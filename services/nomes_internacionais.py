"""Nome da empresa por trás de um ETF/BDR, resolvido só quando ele alerta.

Ordem de resolução, só para os tickers que vão ser notificados:
1. ``instrumentos_internacionais.nome`` no Neon — mas só vale se for
   diferente do próprio ticker (o cadastro automático grava o nome da
   lista da Brapi, que muitas vezes é só o ticker, ex.: NVDC34).
2. Brapi ``GET /quote/{ticker}`` COM o token — sem token a Brapi só
   responde PETR4, MGLU3, VALE3 e ITUB4 e devolve erro MISSING_TOKEN
   para qualquer BDR/ETF. O campo usado é ``longName``.
3. Yahoo (yfinance) ``Ticker("{ticker}.SA").info`` — campo ``longName``.

O nome resolvido é gravado de volta em ``instrumentos_internacionais``
(cache: resolve uma vez). Se nada resolver, o ticker é usado como está
e nenhuma das fontes pode quebrar a notificação.
"""
from __future__ import annotations

import urllib.request
from sqlalchemy import text

CLASSES_INTERNACIONAIS = ("ETF", "BDR")


def _nome_cadastrado(sessao, ticker):
    """Nome do Neon, ignorando o cadastro que repetiu o próprio ticker."""
    try:
        nome = sessao.execute(
            text("SELECT nome FROM instrumentos_internacionais WHERE ticker=:ticker"),
            {"ticker": ticker},
        ).scalar()
    except Exception:
        return None
    nome = (nome or "").strip()
    if not nome or nome.upper() == ticker:
        return None
    return nome


def _nome_brapi(ticker, token, abrir=urllib.request.urlopen):
    """longName da cotação Brapi; exige o token (ver docstring)."""
    from services.brapi_mercado_amplo import BASE, _json_get

    dados = _json_get(BASE + "/quote/" + ticker, token=token, abrir=abrir)
    cotacoes = dados.get("results") or []
    if not cotacoes:
        return None
    cotacao = cotacoes[0]
    nome = (cotacao.get("longName") or cotacao.get("shortName") or "").strip()
    return nome or None


def _nome_yahoo(ticker):
    """longName do Yahoo via yfinance (import preguiçoso: é pesado)."""
    import yfinance as yf

    info = yf.Ticker(f"{ticker}.SA").info or {}
    nome = (info.get("longName") or info.get("shortName") or "").strip()
    return nome or None


def _gravar_nome(sessao, ticker, classe, nome):
    """Cache: upsert só do nome; nunca quebra o fluxo se falhar."""
    try:
        sessao.execute(text("""
            INSERT INTO instrumentos_internacionais
                (ticker, tipo, nome, simbolo_yahoo_br, fonte_cadastro)
            VALUES (:ticker, :tipo, :nome, :yahoo, 'RADAR_NOME_EMPRESA')
            ON CONFLICT (ticker) DO UPDATE SET
                nome = COALESCE(EXCLUDED.nome, instrumentos_internacionais.nome),
                atualizado_em = NOW()
        """), {"ticker": ticker, "tipo": classe, "nome": nome,
               "yahoo": f"{ticker}.SA"})
    except Exception:
        pass


def resolver_nome(sessao, ticker, classe, *, token=None,
                  consultar_brapi=None, consultar_yahoo=None):
    """Resolve o nome da empresa de um ETF/BDR ou retorna None."""
    ticker = str(ticker or "").strip().upper()
    if not ticker or classe not in CLASSES_INTERNACIONAIS:
        return None
    nome = _nome_cadastrado(sessao, ticker)
    if nome:
        return nome
    if token:
        try:
            nome = (consultar_brapi or _nome_brapi)(ticker, token)
        except Exception:
            nome = None
    if not nome:
        try:
            nome = (consultar_yahoo or _nome_yahoo)(ticker)
        except Exception:
            nome = None
    nome = (nome or "").strip()
    if not nome or nome.upper() == ticker:
        return None
    _gravar_nome(sessao, ticker, classe, nome)
    return nome


def anexar_nomes_internacionais(sessao, eventos, *, token=None,
                                consultar_brapi=None, consultar_yahoo=None):
    """Preenche evento["nome"] nos eventos de ETF/BDR que serão enviados."""
    for evento in eventos or []:
        if evento.get("classe") in CLASSES_INTERNACIONAIS:
            nome = resolver_nome(
                sessao, evento.get("ticker"), evento["classe"], token=token,
                consultar_brapi=consultar_brapi,
                consultar_yahoo=consultar_yahoo,
            )
            if nome:
                evento["nome"] = nome
    return eventos

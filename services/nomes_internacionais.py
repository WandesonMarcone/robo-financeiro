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


def _info_yahoo(ticker):
    """Ficha do Yahoo via yfinance (import preguiçoso: é pesado)."""
    import yfinance as yf

    try:
        return yf.Ticker(f"{ticker}.SA").info or {}
    except Exception:
        return {}


def _numero_mercado(valor):
    """Valor de mercado precisa ser número finito e positivo."""
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    return numero if numero == numero and numero > 0 else None


def _texto(valor):
    if not isinstance(valor, str):
        return None
    return valor.strip() or None


def enriquecer_dados(ticker, classe, *, token=None,
                     consultar_brapi=None, consultar_yahoo=None,
                     consultar_info_yahoo=None):
    """Resolve nome/setor/categoria/país/valor de mercado de um ETF/BDR.

    A Brapi ``/quote`` (com token) só entrega o nome (``longName``). O Yahoo
    entrega nome, setor, indústria, país e valor de mercado numa única
    chamada, por isso ele é consultado quando ainda falta algum campo.
    Retorna só os campos resolvidos; nada aqui escreve no banco — o
    chamador decide o que gravar e nunca apaga dado já existente.
    """
    ticker = str(ticker or "").strip().upper()
    if not ticker or classe not in CLASSES_INTERNACIONAIS:
        return {}
    dados = {}
    if token:
        try:
            nome = (consultar_brapi or _nome_brapi)(ticker, token)
        except Exception:
            nome = None
        nome = _texto(nome)
        if nome and nome.upper() != ticker:
            dados["nome"] = nome
    try:
        info = (consultar_info_yahoo or _info_yahoo)(ticker) or {}
    except Exception:
        info = {}
    if "nome" not in dados:
        nome = _texto(info.get("longName") or info.get("shortName"))
        if nome and nome.upper() != ticker:
            dados["nome"] = nome
    # O Yahoo é a única fonte que entrega estes campos; a lista da Brapi
    # já traz setor/subsetor/valor de mercado, então o chamador preenche
    # os vazios com o que voltar daqui.
    setor = _texto(info.get("sector"))
    if setor:
        dados["setor"] = setor
    subsetor = _texto(info.get("industry"))
    if subsetor:
        dados["subsetor"] = subsetor
    pais = _texto(info.get("country"))
    if pais:
        dados["pais"] = pais
    valor_mercado = _numero_mercado(info.get("marketCap"))
    if valor_mercado is not None:
        dados["valor_mercado"] = valor_mercado
    return dados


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

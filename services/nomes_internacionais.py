"""Nome da empresa por trás de um ETF/BDR, lido do catálogo — nunca buscado aqui.

Divisão de responsabilidade (regra geral do sistema):
- Dados descritivos (nome, setor, categoria, país, valor de mercado) são
  gravados UMA VEZ, na primeira captura do ativo, pelo sistema de captura
  que o vir primeiro: o importar do mercado amplo (lista completa da Brapi),
  a descoberta no cadastro ou a coleta noturna. Depois disso ninguém
  reescreve esses campos, porque eles não mudam. Exceção única: correção
  de legado (linhas antigas sem os dados).
- O Radar (alertas) é SOMENTE LEITURA: este módulo só consulta
  ``instrumentos_internacionais.nome`` no Neon. Nenhuma chamada de rede,
  nenhuma escrita no Neon a partir daqui. Sem nome guardado, o evento
  segue só com o ticker.

A resolução de nome/setor/categoria/país/valor de mercado para a captura
vive em ``enriquecer_dados()`` abaixo: ela NÃO escreve no banco — o
chamador decide o que gravar e nunca apaga dado já existente.
"""
from __future__ import annotations

import urllib.request
from sqlalchemy import text

CLASSES_INTERNACIONAIS = ("ETF", "BDR")


def nome_cadastrado(sessao, ticker):
    """Nome guardado no Neon, ignorando o cadastro que repetiu o ticker.

    Somente leitura: um SELECT. O cadastro automático grava o nome da
    lista da Brapi, que muitas vezes é só o ticker (ex.: NVDC34) — isso
    não é nome de empresa e vale como "sem nome".
    """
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


def anexar_nomes_cadastrados(sessao, eventos):
    """Preenche evento["nome"] nos eventos de ETF/BDR com o nome guardado.

    Somente leitura: um SELECT por ticker, sem chamada de rede e sem
    escrita no Neon. Evento sem nome guardado segue só com o ticker.
    """
    for evento in eventos or []:
        if evento.get("classe") in CLASSES_INTERNACIONAIS:
            nome = nome_cadastrado(sessao, evento.get("ticker"))
            if nome:
                evento["nome"] = nome
    return eventos


def _nome_brapi(ticker, token, abrir=urllib.request.urlopen):
    """longName da cotação Brapi; exige o token (ver docstring do módulo)."""
    from services.brapi_mercado_amplo import BASE, _json_get

    dados = _json_get(BASE + "/quote/" + ticker, token=token, abrir=abrir)
    cotacoes = dados.get("results") or []
    if not cotacoes:
        return None
    cotacao = cotacoes[0]
    nome = (cotacao.get("longName") or cotacao.get("shortName") or "").strip()
    return nome or None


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

"""Amostra de fechamento de ações, FIIs, ETFs e BDRs via lista pública da brapi.

Nenhuma chamada autenticada: a cota mensal do token acabou em 2026-12-17
(75 bloqueadas) e derrubou o Radar três vezes no dia. A data do pregão é
conferida pela cotação pública da PETR4 (sentinela: ``regularMarketTime``
do pregão, cruzada com preço/variação da lista de ações); a MXRF11 precisa
constar da lista de
FIIs com preço/variação/volume válidos. As listas de ações, units, FIIs,
ETFs e BDRs são públicas; não há consulta por ticker. Todo ETF/BDR novo
na lista entra no universo do Radar no dia.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

BASE = "https://brapi.dev/api"
SUBTIPOS = {"stock": "ACAO", "unit": "ACAO", "fii": "FII", "etf": "ETF", "bdr": "BDR"}
# A Brapi oscila (429/5xx e timeouts curtos). Retentar erros transitórios
# evita derrubar o importar inteiro por uma falha de segundos; erros
# definitivos (4xx fora 429, resposta inválida) não são retentados.
# Exceção: 429/403 em chamada AUTENTICADA é cota esgotada, não oscilação —
# retentar só queima slot do contador e do provedor, então falha rápido
# com erro nomeado. Chamada pública não consome cota e segue retentando.
TENTATIVAS_BRAPI = 3
ESPERAS_BRAPI_SEGUNDOS = (1, 3, 9)


def _decimal(valor):
    try:
        numero = Decimal(str(valor))
        return numero if numero.is_finite() else None
    except (TypeError, InvalidOperation, ValueError):
        return None


def _erro_brapi_tentavel(exc, *, autenticada=False):
    """Só erros transitórios da fonte são retentados: 429/5xx e rede/timeout.

    Em chamada autenticada, 429/403 é cota esgotada: não retenta.
    """
    if isinstance(exc, urllib.error.HTTPError):
        if autenticada and exc.code in (403, 429):
            return False
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, TimeoutError))


def _json_get(url, *, token=None, abrir=urllib.request.urlopen, dormir=None,
              antes_chamada_autenticada=None):
    dormir = dormir or time.sleep
    cabecalhos = {"Accept": "application/json", "User-Agent": "robo-financeiro/2.0"}
    if token:
        cabecalhos["Authorization"] = "Bearer " + token
    ultimo_erro = None
    for tentativa in range(TENTATIVAS_BRAPI):
        # Cada tentativa autenticada é reservada/contada ANTES de sair,
        # inclusive retentativa após 429/5xx/rede: o provedor recebeu (ou
        # pode ter recebido) a chamada anterior, então ela não é devolvida.
        # Se o contador barrar (teto), a exceção sobe sem nova chamada e
        # sem entrar na retentativa. Chamada pública não passa pelo contador.
        if token and antes_chamada_autenticada is not None:
            antes_chamada_autenticada()
        try:
            with abrir(urllib.request.Request(url, headers=cabecalhos), timeout=30) as resposta:
                if resposta.status != 200:
                    raise urllib.error.HTTPError(
                        url, resposta.status, f"brapi HTTP {resposta.status}",
                        hdrs=None, fp=None)
                dados = json.load(resposta)
            if not isinstance(dados, dict):
                raise ValueError("resposta brapi inválida")
            return dados
        except Exception as exc:
            if token and isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 429):
                raise RuntimeError(
                    f"brapi cota autenticada esgotada (HTTP {exc.code}); "
                    "sem retentativa para não queimar cota") from exc
            if not _erro_brapi_tentavel(exc, autenticada=bool(token)) or tentativa == TENTATIVAS_BRAPI - 1:
                raise
            ultimo_erro = exc
            dormir(ESPERAS_BRAPI_SEGUNDOS[tentativa])
    raise ultimo_erro  # inalcançável: a última tentativa sempre propaga


def _conferir_pregao(ticker, referencia, *, token=None, abrir=urllib.request.urlopen,
                     dormir=None, antes_chamada_autenticada=None):
    dados = _json_get(BASE + "/quote/" + ticker, token=token, abrir=abrir, dormir=dormir,
                      antes_chamada_autenticada=antes_chamada_autenticada)
    cotacoes = dados.get("results") or []
    if not cotacoes or cotacoes[0].get("symbol") != ticker:
        raise ValueError(f"cotação de referência ausente: {ticker}")
    cotacao = cotacoes[0]
    instante = datetime.fromisoformat(cotacao["regularMarketTime"].replace("Z", "+00:00"))
    if instante.astimezone(ZoneInfo("America/Sao_Paulo")).date() != referencia:
        raise ValueError(f"pregão de {ticker} não é {referencia}: fonte desatualizada ou sem pregão")
    return cotacao


def buscar_lote(referencia: date, *, abrir=urllib.request.urlopen, dormir=None):
    """Seis chamadas públicas, nenhuma autenticada, sem consulta por ativo.

    A PETR4 (cotação pública) é a sentinela da data do pregão e é cruzada
    com a lista de ações; a MXRF11 precisa constar da lista de FIIs.
    Sem token, a cota autenticada zerada não derruba mais o Radar.

    A lista pública (``/quote/list``) NÃO traz ``requestedAt`` — conferido
    ao vivo em 2026-12-18 nas 5 classes; só ``/quote/{ticker}`` traz. A
    PR #226 exigia o campo na lista e o importar de 18/12 02:00 recusou
    o pregão de 17/12 (``lista de stock sem requestedAt``), derrubando
    também o diário das 02:15. Se um dia a lista passar a trazer
    ``requestedAt``, ele é validado; ausente, a âncora da data é a
    sentinela PETR4 (``regularMarketTime`` + cruzamento com a lista).
    Limite conhecido: as listas de unit/fii/etf/bdr não têm carimbo
    público próprio (cotação por ticker dessas classes é autenticada),
    então um atraso isolado de uma delas não é detectável aqui.
    """
    sentinelas = {
        "PETR4": _conferir_pregao("PETR4", referencia, abrir=abrir, dormir=dormir),
    }
    ativos, cotacoes, vistos = set(), [], set()
    for subtipo, classe in SUBTIPOS.items():
        pagina, recebidos, total_esperado = 1, 0, None
        while True:
            url = BASE + "/quote/list?" + urllib.parse.urlencode(
                {"subType": subtipo, "limit": 2000, "page": pagina})
            dados = _json_get(url, abrir=abrir, dormir=dormir)
            itens = dados.get("stocks")
            if not isinstance(itens, list) or dados.get("totalCount") is None:
                raise ValueError(f"lista de {subtipo} sem cobertura verificável")
            total = int(dados["totalCount"])
            # requestedAt não existe na lista pública hoje (ver docstring);
            # quando vier, precisa ser da referência em diante.
            instante_lista = dados.get("requestedAt")
            if instante_lista:
                instante = datetime.fromisoformat(instante_lista.replace("Z", "+00:00"))
                if instante.astimezone(ZoneInfo("America/Sao_Paulo")).date() < referencia:
                    raise ValueError(f"lista de {subtipo} desatualizada")
            if total_esperado is None:
                total_esperado = total
            if total != total_esperado or (dados.get("hasNextPage") and not itens):
                raise ValueError(f"paginação incoerente para {subtipo}")
            recebidos += len(itens)
            for item in itens:
                if item.get("subType") != subtipo:
                    raise ValueError(f"subtipo inesperado na lista: {subtipo}")
                ticker = str(item.get("stock") or "").upper()
                horario = item.get("regularMarketTime")
                if horario is not None:
                    instante_ativo = (datetime.fromtimestamp(horario, ZoneInfo("UTC"))
                                      if isinstance(horario, (int, float))
                                      else datetime.fromisoformat(str(horario).replace("Z", "+00:00")))
                    if (instante_ativo.tzinfo is None or
                            instante_ativo.astimezone(ZoneInfo("America/Sao_Paulo")).date() != referencia):
                        raise ValueError(f"pregão divergente para {ticker}")
                preco, variacao, volume = (_decimal(item.get(c)) for c in ("close", "change", "volume"))
                if (not ticker.isalnum() or not 4 <= len(ticker) <= 10 or
                        preco is None or preco <= 0 or variacao is None or
                        variacao <= -100 or volume is None or volume < 0):
                    raise ValueError(f"cotação inválida na lista {subtipo}: {ticker}")
                # O mercado fracionário repete a mesma ação com sufixo F.
                # Validamos a paginação completa, mas não criamos outro alerta.
                if classe == "ACAO" and ticker.endswith("F"):
                    continue
                chave = (classe, ticker)
                if chave in vistos:
                    raise ValueError(f"ticker duplicado: {ticker}")
                vistos.add(chave)
                ativos.add(chave)
                cotacoes.append({"classe": classe, "ticker": ticker, "data": referencia,
                    "preco": preco, "variacao_dia": variacao,
                    "volume": preco * volume,  # estimativa em R$, não número de negócios
                    # Descritivos da lista, para o catálogo na primeira
                    # captura do ativo (regra "escrever uma vez"): o nome
                    # muitas vezes é só o ticker; setor, categoria e valor
                    # de mercado já vêm no payload. O país não vem na lista.
                    "nome": (str(item.get("name") or "").strip() or ticker),
                    "setor": item.get("sector"),
                    "subsetor": item.get("subsector"),
                    "valor_mercado": _decimal(item.get("market_cap"))})
                if ticker in sentinelas:
                    detalhe = sentinelas[ticker]
                    valor = _decimal(detalhe.get("regularMarketPrice"))
                    mudanca = _decimal(detalhe.get("regularMarketChangePercent"))
                    if valor is None or mudanca is None or abs(preco - valor) > Decimal("0.01") or abs(variacao - mudanca) > Decimal("0.15"):
                        raise ValueError(f"lista de {subtipo} diverge da cotação de {ticker}")
            if not dados.get("hasNextPage"):
                if recebidos != total:
                    raise ValueError(f"lista {subtipo} truncada: {recebidos}/{total}")
                break
            if pagina >= 2:
                raise ValueError("paginação brapi excedeu duas páginas por classe")
            pagina += 1
    if not {"PETR4", "MXRF11"} <= {ticker for _, ticker in ativos}:
        raise ValueError("sentinelas não constam das listas completas")
    return ativos, cotacoes

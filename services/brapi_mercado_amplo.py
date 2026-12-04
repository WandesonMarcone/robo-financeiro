"""Amostra de fechamento de ações e FIIs via lista pública da brapi.

O token gratuito é usado só para conferir uma cotação de FII por pregão.
As listas de ações, units e FIIs são públicas; não há consulta por ticker.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

BASE = "https://brapi.dev/api"
SUBTIPOS = {"stock": "ACAO", "unit": "ACAO", "fii": "FII"}


def _decimal(valor):
    try:
        numero = Decimal(str(valor))
        return numero if numero.is_finite() else None
    except (TypeError, InvalidOperation, ValueError):
        return None


def _json_get(url, *, token=None, abrir=urllib.request.urlopen):
    cabecalhos = {"Accept": "application/json", "User-Agent": "robo-financeiro/2.0"}
    if token:
        cabecalhos["Authorization"] = "Bearer " + token
    with abrir(urllib.request.Request(url, headers=cabecalhos), timeout=30) as resposta:
        if resposta.status != 200:
            raise RuntimeError(f"brapi HTTP {resposta.status}")
        dados = json.load(resposta)
    if not isinstance(dados, dict):
        raise ValueError("resposta brapi inválida")
    return dados


def _conferir_pregao(ticker, referencia, *, token=None, abrir=urllib.request.urlopen):
    dados = _json_get(BASE + "/quote/" + ticker, token=token, abrir=abrir)
    cotacoes = dados.get("results") or []
    if not cotacoes or cotacoes[0].get("symbol") != ticker:
        raise ValueError(f"cotação de referência ausente: {ticker}")
    cotacao = cotacoes[0]
    instante = datetime.fromisoformat(cotacao["regularMarketTime"].replace("Z", "+00:00"))
    if instante.astimezone(ZoneInfo("America/Sao_Paulo")).date() != referencia:
        raise ValueError(f"pregão de {ticker} não é {referencia}: fonte desatualizada ou sem pregão")
    return cotacao


def buscar_lote(referencia: date, *, token: str, abrir=urllib.request.urlopen):
    """Até sete chamadas públicas e uma autenticada, sem consulta por ativo."""
    if not token:
        raise RuntimeError("BRAPI_TOKEN ausente para conferir a data dos FIIs")
    sentinelas = {
        "PETR4": _conferir_pregao("PETR4", referencia, abrir=abrir),
        "MXRF11": _conferir_pregao("MXRF11", referencia, token=token, abrir=abrir),
    }
    ativos, cotacoes, vistos = set(), [], set()
    for subtipo, classe in SUBTIPOS.items():
        pagina, recebidos, total_esperado = 1, 0, None
        while True:
            url = BASE + "/quote/list?" + urllib.parse.urlencode(
                {"subType": subtipo, "limit": 2000, "page": pagina})
            dados = _json_get(url, abrir=abrir)
            itens = dados.get("stocks")
            if not isinstance(itens, list) or dados.get("totalCount") is None:
                raise ValueError(f"lista de {subtipo} sem cobertura verificável")
            total = int(dados["totalCount"])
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
                    "volume": preco * volume})  # estimativa em R$, não número de negócios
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

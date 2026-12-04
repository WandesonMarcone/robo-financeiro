"""Validação de um lote EOD licenciado de ações e FIIs de toda a B3.

O arquivo do provedor deve conter o universo elegível, inclusive ativos sem
negociação. A rotina não descobre tickers por raspagem de páginas públicas.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from services.movimentos_mercado import classificar_movimento, chave_evento

CLASSES = ("ACAO", "FII")
CAMPOS = {"ticker", "classe", "data", "fechamento", "volume", "negocios", "ativo", "ajustado"}


def _decimal(valor):
    try:
        resultado = Decimal(str(valor))
        return resultado if resultado.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def ler_lote(conteudo, referencia):
    """Falha fechado para lote truncado, duplicado ou com dados não ajustados."""
    if len(conteudo) > 25_000_000:
        raise ValueError("arquivo acima do limite de 25 MB")
    leitor = csv.DictReader(io.StringIO(conteudo.decode("utf-8-sig")))
    if not leitor.fieldnames or not CAMPOS <= set(leitor.fieldnames):
        raise ValueError("colunas obrigatórias ausentes")
    vistos, ativos, cotacoes = set(), set(), []
    for linha in leitor:
        classe, ticker = (linha["classe"] or "").strip().upper(), (linha["ticker"] or "").strip().upper()
        # Um arquivo do provedor pode incluir outras classes; elas não entram
        # no universo, na cobertura, no histórico nem nas notificações.
        if classe in {"ETF", "BDR"}:
            continue
        if classe not in CLASSES or not ticker or len(ticker) > 20 or not ticker.isalnum():
            raise ValueError("classe ou ticker inválido")
        if linha["data"] != referencia.isoformat() or linha["ativo"] not in {"0", "1"}:
            raise ValueError("data ou estado do instrumento inválido")
        chave = (classe, ticker)
        if chave in vistos:
            raise ValueError(f"instrumento duplicado: {classe}/{ticker}")
        vistos.add(chave)
        if linha["ativo"] == "0":
            continue
        ativos.add(chave)
        # Ajustes de desdobramento e agrupamento são indispensáveis para um
        # comparativo de preços. Sem ajuste, não alertamos movimentos falsos.
        if linha["ajustado"] != "1":
            raise ValueError(f"preço sem ajuste corporativo: {ticker}")
        preco, volume = _decimal(linha["fechamento"]), _decimal(linha["volume"])
        try:
            negocios = int(linha["negocios"])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"negócios inválidos: {ticker}") from exc
        if preco is None or volume is None or preco <= 0 or volume < 0 or negocios < 0:
            raise ValueError(f"cotação inválida: {ticker}")
        cotacoes.append({"classe": classe, "ticker": ticker, "data": referencia,
                          "preco": preco, "volume": volume, "negocios": negocios})
    if not ativos:
        raise ValueError("universo vazio")
    return ativos, cotacoes


def verificar_cobertura(ativos, anterior, minimos):
    """Exige piso explícito no primeiro dia e continuidade nas próximas cargas."""
    contagens = {c: sum(classe == c for classe, _ in ativos) for c in CLASSES}
    if any(contagens[c] < minimos[c] for c in CLASSES):
        raise ValueError(f"universo abaixo do mínimo: {contagens}")
    if anterior:
        for classe in CLASSES:
            antes = {ticker for tipo, ticker in anterior if tipo == classe}
            agora = {ticker for tipo, ticker in ativos if tipo == classe}
            faltantes = antes - agora
            if len(faltantes) > max(1, len(antes) // 20):
                raise ValueError(f"universo {classe} reduziu mais de 5%: {len(faltantes)} ausentes")
    return contagens


def calcular_ranking(cotacoes, historico, configuracao, periodo, referencia, *,
                    volume_minimo=Decimal("100000"), negocios_minimos=10, preco_minimo=Decimal("1"),
                    top_n=2):
    """Dois sentidos por classe, sem interpolar dias ausentes ou preços sem ajuste."""
    if periodo not in {"diario", "semanal"}:
        raise ValueError("período inválido")
    grupos = defaultdict(list)
    for item in historico:
        grupos[(item["classe"], item["ticker"])].append(item)
    rankings = defaultdict(list)
    for atual in cotacoes:
        if atual["classe"] not in CLASSES or atual["data"] != referencia or atual["preco"] < preco_minimo:
            continue
        if atual["volume"] < volume_minimo or atual["negocios"] < negocios_minimos:
            continue
        pontos = sorted((p for p in grupos[(atual["classe"], atual["ticker"])]
                         if p["data"] < referencia), key=lambda p: p["data"], reverse=True)
        if periodo == "diario":
            # Sábado não é um pregão; a referência semanal é sexta-feira.
            candidatos = [p for p in pontos if 0 < (referencia - p["data"]).days <= 4]
        else:
            candidatos = [p for p in pontos if referencia - timedelta(days=10) <= p["data"]
                          <= referencia - timedelta(days=7)]
        if not candidatos:
            continue
        anterior = candidatos[0]
        if anterior["preco"] < preco_minimo:
            continue
        movimento = classificar_movimento(atual["classe"], periodo, atual["preco"],
                                          anterior["preco"], configuracao)
        if movimento:
            evento = {**movimento, "ticker": atual["ticker"], "referencia": referencia,
                      "data_anterior": anterior["data"], "preco_anterior": anterior["preco"],
                      "preco_atual": atual["preco"], "fonte": "MARKET_WIDE_EOD",
                      "chave": chave_evento(atual["ticker"], atual["classe"], periodo,
                                            referencia, movimento["direcao"])}
            rankings[(atual["classe"], movimento["direcao"])].append(evento)
    return [e for classe in CLASSES for direcao in ("queda", "alta")
            for e in sorted(rankings[(classe, direcao)],
                            key=lambda e: (-abs(e["variacao"]), e["ticker"]))[:top_n]]

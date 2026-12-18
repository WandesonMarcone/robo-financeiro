"""Validação e classificação de ações, FIIs, ETFs e BDRs no universo amplo da fonte."""
from __future__ import annotations

import csv
import io
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from services.movimentos_mercado import classificar_movimento, chave_evento

logger = logging.getLogger(__name__)

CLASSES = ("ACAO", "FII", "ETF", "BDR")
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
    """Exige piso explícito no primeiro dia e continuidade nas próximas cargas.

    O piso por classe continua fatal: sem universo mínimo não há carga válida.
    Já uma redução maior que 5% em relação à carga anterior vira alerta
    (log + aviso no stdout, visível no log do Actions) em vez de derrubar
    o importar: remoções legítimas de tickers deslistados e listas
    momentaneamente incompletas da fonte não podem invalidar o fechamento.
    """
    contagens = {c: sum(classe == c for classe, _ in ativos) for c in CLASSES}
    if any(contagens[c] < minimos[c] for c in CLASSES):
        raise ValueError(f"universo abaixo do mínimo: {contagens}")
    if anterior:
        for classe in CLASSES:
            # O primeiro lote legado da brapi continha tickers fracionários.
            # A comparação de continuidade usa apenas os códigos regulares.
            antes = {ticker for tipo, ticker in anterior if tipo == classe
                     and not (classe == "ACAO" and ticker.endswith("F"))}
            agora = {ticker for tipo, ticker in ativos if tipo == classe}
            faltantes = antes - agora
            if len(faltantes) > max(1, len(antes) // 20):
                mensagem = (f"universo {classe} reduziu mais de 5%: "
                            f"{len(faltantes)} ausentes: "
                            f"{', '.join(sorted(faltantes)[:20])}")
                logger.warning(mensagem)
                print(f"⚠️ ALERTA cobertura: {mensagem} — universo novo será "
                      f"importado; conferir se as remoções são legítimas.")
    return contagens


def calcular_ranking(cotacoes, historico, configuracao, periodo, referencia, *,
                    volume_minimo=Decimal("100000"), negocios_minimos=10, preco_minimo=Decimal("1"),
                    top_n=None):
    """Todos os movimentos acima do limite, filtrando liquidez e séries incoerentes."""
    if periodo not in {"diario", "semanal"}:
        raise ValueError("período inválido")
    grupos = defaultdict(list)
    for item in historico:
        grupos[(item["classe"], item["ticker"])].append(item)
    rankings = defaultdict(list)
    for atual in cotacoes:
        if atual["classe"] not in CLASSES or atual["data"] != referencia or atual["preco"] < preco_minimo:
            continue
        if atual["volume"] < volume_minimo or atual.get("negocios", 0) < negocios_minimos:
            continue
        pontos = sorted((p for p in grupos[(atual["classe"], atual["ticker"])]
                         if p["data"] < referencia), key=lambda p: p["data"], reverse=True)
        if "variacao_dia" in atual:
            if periodo == "diario":
                fator = Decimal("1") + Decimal(str(atual["variacao_dia"])) / 100
                if pontos and (referencia - pontos[0]["data"]).days <= 4:
                    bruto = (atual["preco"] / pontos[0]["preco"] - 1) * 100
                    if abs(bruto - Decimal(str(atual["variacao_dia"]))) > 1:
                        continue  # possível ajuste corporativo, ativo sem pregão ou fonte desatualizada
                data_anterior = pontos[0]["data"] if pontos else referencia - timedelta(days=1)
            else:
                inicio = referencia - timedelta(days=referencia.weekday())
                semana = sorted((p for p in [atual, *pontos] if inicio <= p["data"] <= referencia),
                                key=lambda p: p["data"])
                if len(semana) < 4 or len({p["data"] for p in semana}) != len(semana):
                    continue
                if any(abs((depois["preco"] / antes["preco"] - 1) * 100 -
                           Decimal(str(depois["variacao_dia"]))) > 1
                       for antes, depois in zip(semana, semana[1:])):
                    continue
                fator = Decimal("1")
                for ponto in semana:
                    fator *= 1 + Decimal(str(ponto["variacao_dia"])) / 100
                data_anterior = inicio - timedelta(days=1)
            if fator <= 0:
                continue
            preco_anterior = atual["preco"] / fator
        else:
            if periodo == "diario":
                candidatos = [p for p in pontos if 0 < (referencia - p["data"]).days <= 4]
            else:
                candidatos = [p for p in pontos if referencia - timedelta(days=10) <= p["data"]
                              <= referencia - timedelta(days=7)]
            if not candidatos or candidatos[0]["preco"] < preco_minimo:
                continue
            preco_anterior, data_anterior = candidatos[0]["preco"], candidatos[0]["data"]
        movimento = classificar_movimento(atual["classe"], periodo, atual["preco"],
                                          preco_anterior, configuracao)
        if movimento:
            evento = {**movimento, "ticker": atual["ticker"], "referencia": referencia,
                      "data_anterior": data_anterior, "preco_anterior": preco_anterior,
                      "preco_atual": atual["preco"],
                      # Fonte rotulada da carga (BRAPI_LIST, COTAHIST...):
                      # evento de recuperação não se disfarça de brapi.
                      "fonte": atual.get("fonte") or (
                          "BRAPI_LIST" if "variacao_dia" in atual else "MARKET_WIDE_EOD"),
                      "chave": chave_evento(atual["ticker"], atual["classe"], periodo,
                                            referencia, movimento["direcao"]),
                      # Descritivos da lista Brapi, com as mesmas chaves de
                      # buscar_lote (a PR #142 ainda não os inclui no evento).
                      # Ficam no evento e no resumo/auditoria do run: a tabela
                      # `ativos` não tem colunas descritivas e o diário não
                      # escreve na planilha, então a gravação deles acontece
                      # pela noturna, quando ela cria a linha da planilha.
                      # No caminho de produção o ranking relê as cotações de
                      # mercado_cotacoes_eod, que não persiste os descritivos
                      # — nesse caminho eles chegam como None até um follow-up
                      # persistir as colunas (sem migração nesta PR).
                      "nome": atual.get("nome"), "setor": atual.get("setor"),
                      "subsetor": atual.get("subsetor"),
                      "valor_mercado": atual.get("valor_mercado")}
            rankings[(atual["classe"], movimento["direcao"])].append(evento)
    return [e for classe in CLASSES for direcao in ("queda", "alta")
            for e in sorted(rankings[(classe, direcao)],
                            key=lambda e: (-abs(e["variacao"]), e["ticker"]))[:top_n]]

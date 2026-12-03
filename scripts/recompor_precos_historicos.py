"""Recompõe somente preços de fechamento ausentes, com data e fonte reais.

Uso: python -m scripts.recompor_precos_historicos --inicio 2026-11-30 --fim 2026-12-03
O fim é exclusivo. Indicadores fundamentalistas históricos não são reconstruídos.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from math import isfinite

import yfinance as yf
from sqlalchemy import select

from pipeline_dados.banco_dados import Ativo, TipoAtivo
from pipeline_dados.conexao import obter_session_factory
from pipeline_dados.modelos_snapshots import SnapshotAcao, SnapshotFii
from pipeline_dados.repositorio_snapshots import persistir_snapshots


def extrair_fechamentos(quadro, simbolo):
    """Lê Close (não Adj Close); ausência nunca vira preço zero."""
    try:
        serie = quadro[simbolo]["Close"]
    except (KeyError, TypeError):
        try:
            colunas = quadro["Close"]
            serie = colunas[simbolo] if hasattr(colunas, "columns") else colunas
        except (KeyError, TypeError):
            return {}
    saida = {}
    for indice, bruto in serie.items():
        try:
            preco = float(bruto)
            if isfinite(preco) and preco > 0:
                dia = indice.date() if hasattr(indice, "date") else date.fromisoformat(str(indice)[:10])
                saida[dia] = preco
        except (TypeError, ValueError):
            continue
    return saida


def recompor(inicio, fim, ticker=None, fabrica=None, baixar=None):
    if fim <= inicio or fim > date.today() + timedelta(days=1) or (fim - inicio).days > 31:
        raise ValueError("Intervalo inválido; use até 31 dias encerrados (fim exclusivo)")
    fabrica = fabrica or obter_session_factory()
    baixar = baixar or yf.download
    with fabrica() as sessao:
        query = select(Ativo.id, Ativo.ticker, Ativo.tipo)
        if ticker:
            query = query.where(Ativo.ticker == ticker.upper())
        ativos = sessao.execute(query).all()
        if ticker and not ativos:
            raise ValueError(f"Ticker não cadastrado: {ticker}")
        existentes = {}
        for tipo, modelo in ((TipoAtivo.ACAO, SnapshotAcao), (TipoAtivo.FII, SnapshotFii)):
            existentes[tipo] = {
                (ident, dia) for ident, dia in sessao.execute(
                    select(modelo.ativo_id, modelo.data_referencia).where(
                        modelo.data_referencia >= inicio, modelo.data_referencia < fim,
                        modelo.preco.is_not(None)
                    )
                ).all()
            }

    candidatos = [(ident, codigo, tipo) for ident, codigo, tipo in ativos
                  if tipo in existentes and any(
                      (ident, inicio + timedelta(days=offset)) not in existentes[tipo]
                      for offset in range((fim - inicio).days)
                      if (inicio + timedelta(days=offset)).weekday() < 5
                  )]
    resumo = {"ativos": len(candidatos), "gravados": 0, "sem_fechamento": []}
    agora = datetime.now()
    for offset in range(0, len(candidatos), 25):
        lote = candidatos[offset:offset + 25]
        simbolos = [codigo + ".SA" for _, codigo, _ in lote]
        quadro = baixar(tickers=simbolos, start=inicio.isoformat(), end=fim.isoformat(),
                       auto_adjust=False, progress=False, threads=False, group_by="ticker")
        por_dia = {}
        for ident, codigo, tipo in lote:
            fechamentos = extrair_fechamentos(quadro, codigo + ".SA")
            for dia, preco in fechamentos.items():
                if not inicio <= dia < fim or (ident, dia) in existentes[tipo]:
                    continue
                chave = (tipo, dia)
                por_dia.setdefault(chave, []).append({
                    "ticker": codigo, "preco": preco, "data_coleta": agora,
                    "fonte": "Yahoo Finance (Close histórico)",
                    "fonte_primaria": "Yahoo Finance",
                    "url_origem": f"https://finance.yahoo.com/quote/{codigo}.SA/history/",
                })
            if not fechamentos:
                resumo["sem_fechamento"].append(codigo)
        for (tipo, dia), payloads in por_dia.items():
            resultado = persistir_snapshots(
                payloads if tipo == TipoAtivo.ACAO else [],
                payloads if tipo == TipoAtivo.FII else [], dia, session_factory=fabrica
            )
            resumo["gravados"] += resultado["acoes_gravadas"] + resultado["fiis_gravados"]
    if candidatos and not resumo["gravados"]:
        raise RuntimeError("Fonte sem fechamentos válidos para os ativos e datas pendentes")
    print(resumo)
    return resumo


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inicio", required=True, type=date.fromisoformat)
    parser.add_argument("--fim", required=True, type=date.fromisoformat)
    parser.add_argument("--ticker", help="Opcional: recompor apenas um ativo")
    args = parser.parse_args()
    recompor(args.inicio, args.fim, args.ticker)

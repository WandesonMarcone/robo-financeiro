"""Reaproveita a triagem existente antes de entregar movimentos do mercado amplo."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import text


def filtrar_por_oportunidade(sessao, eventos, referencia):
    """Mantém a auditoria de preços intacta e entrega apenas ativos qualificados.

    Ações usam a última triagem auditável do garimpo. FIIs reutilizam os
    indicadores persistidos e a mesma função de seleção do garimpo. Ausência
    de fundamentos recentes nunca equivale a aprovação.
    """
    from config import FILTROS_FIXOS
    from modules.relatorio_mercado import eh_oportunidade_fii

    if not eventos:
        return [], {"aprovados": 0, "reprovados": 0, "sem_dados": 0}
    inicio = referencia - timedelta(days=7)
    acoes = sessao.execute(text("""
        SELECT ticker,elegivel FROM (
            SELECT ticker,elegivel,ROW_NUMBER() OVER
                (PARTITION BY ticker ORDER BY referencia_em DESC, criado_em DESC) AS pos
            FROM oportunidades_triagem
            WHERE classe='ACAO' AND fonte='TRIAGEM_MERCADO'
              AND referencia_em BETWEEN :inicio AND :referencia
        ) triagem WHERE pos=1
    """), {"inicio": inicio, "referencia": referencia}).all()
    fiis = sessao.execute(text("""
        SELECT ticker,pvp,dy,liquidez FROM (
            SELECT a.ticker,s.pvp,s.dy,s.liquidez,ROW_NUMBER() OVER
                (PARTITION BY a.ticker ORDER BY s.data_referencia DESC, s.id DESC) AS pos
            FROM snapshots_fiis s JOIN ativos a ON a.id=s.ativo_id
            WHERE s.data_referencia BETWEEN :inicio AND :referencia
        ) indicadores WHERE pos=1
    """), {"inicio": inicio, "referencia": referencia}).all()
    aprovadas = {str(ticker).upper() for ticker, elegivel in acoes if elegivel}
    analisadas = {str(ticker).upper() for ticker, _ in acoes}
    fiis_avaliados = set()
    for ticker, pvp, dy, liquidez in fiis:
        ticker = str(ticker).upper()
        if None in (pvp, dy, liquidez):
            continue
        fiis_avaliados.add(ticker)
        if eh_oportunidade_fii(pvp, dy, liquidez, filtros=FILTROS_FIXOS["fii"]):
            aprovadas.add(ticker)
    contagem = Counter()
    resultado = []
    for evento in eventos:
        ticker = evento["ticker"].upper()
        avaliados = analisadas if evento["classe"] == "ACAO" else fiis_avaliados
        if ticker in aprovadas:
            resultado.append(evento)
            contagem["aprovados"] += 1
        elif ticker in avaliados:
            contagem["reprovados"] += 1
        else:
            contagem["sem_dados"] += 1
    return resultado, {chave: contagem[chave] for chave in ("aprovados", "reprovados", "sem_dados")}

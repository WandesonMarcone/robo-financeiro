"""Lê os históricos existentes e prepara movimentos do mercado com referência verificável."""
from __future__ import annotations

from datetime import date, timedelta
from sqlalchemy import text
from services.movimentos_mercado import classificar_movimento, chave_evento

FONTES = {
    "ACAO": ("snapshots_acoes", "ativos", "ativo_id", "preco"),
    "FII": ("snapshots_fiis", "ativos", "ativo_id", "preco"),
    "ETF": ("observacoes_instrumentos_internacionais", "instrumentos_internacionais", "instrumento_id", "fechamento"),
    "BDR": ("observacoes_instrumentos_internacionais", "instrumentos_internacionais", "instrumento_id", "fechamento"),
}


def ler_movimentos(sessao, classe, periodo, referencia=None):
    """Últimos dois pregões ou último pregão anterior à semana corrente.

    Nunca usa preço de abertura ou cotação intradiária. Sem duas referências
    distintas o instrumento não gera evento.
    """
    if classe not in FONTES or periodo not in {"diario", "semanal"}:
        raise ValueError("classe ou período inválido")
    tabela, cadastro, chave, preco = FONTES[classe]
    data = "s.data_referencia" if classe in {"ACAO", "FII"} else "s.referencia_em::date"
    filtro = "" if classe in {"ACAO", "FII"} else "AND i.tipo=:classe"
    referencia = referencia or date.today()
    rows = sessao.execute(text(f"""
        SELECT i.ticker,{data} AS dia,s.{preco} AS preco
        FROM {tabela} s JOIN {cadastro} i ON i.id=s.{chave}
        WHERE {data}<=:referencia AND {data}>=:inicio
          AND s.{preco}>0 {filtro}
        ORDER BY i.ticker,{data} DESC
    """), {"classe": classe, "referencia": referencia,
           "inicio": referencia - timedelta(days=17)}).mappings().all()
    grupos = {}
    for row in rows:
        dia = row["dia"]
        if isinstance(dia, str):
            dia = date.fromisoformat(dia[:10])
        if isinstance(dia, date):
            grupos.setdefault(row["ticker"], []).append((dia, row["preco"]))
    resultados = []
    for ticker, pontos in grupos.items():
        atual = pontos[0]
        if (periodo == "diario" and atual[0] != referencia) or (periodo == "semanal" and atual[0] < referencia - timedelta(days=4)):
            continue
        if periodo == "diario":
            anteriores = [p for p in pontos[1:] if p[0] < atual[0]]
        else:
            alvo = atual[0] - timedelta(days=7)
            anteriores = [p for p in pontos[1:] if p[0] <= alvo]
        if anteriores:
            resultados.append({"ticker": ticker, "classe": classe, "periodo": periodo,
                               "referencia": atual[0], "preco_atual": atual[1],
                               "preco_anterior": anteriores[0][1],
                               "data_anterior": anteriores[0][0]})
    return resultados


def calcular_alertas(sessao, configuracao, periodo="diario", referencia=None, classes=None):
    eventos = []
    selecionadas = tuple(classes) if classes is not None else tuple(FONTES)
    if not selecionadas or any(classe not in FONTES for classe in selecionadas):
        raise ValueError("classes de alerta inválidas")
    for classe in selecionadas:
        for item in ler_movimentos(sessao, classe, periodo, referencia):
            movimento = classificar_movimento(classe, periodo, item["preco_atual"],
                                              item["preco_anterior"], configuracao)
            if movimento:
                eventos.append({**item, **movimento,
                                "chave": chave_evento(item["ticker"], classe, periodo,
                                                      item["referencia"], movimento["direcao"])})
    return sorted(eventos, key=lambda e: abs(e["variacao"]), reverse=True)

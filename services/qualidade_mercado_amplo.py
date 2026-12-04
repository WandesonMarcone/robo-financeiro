"""Reaproveita a triagem existente antes de entregar movimentos do mercado amplo."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import text


def _buscar_indicadores_fii_fundamentus(tickers):
    """Busca uma tabela única de indicadores para FIIs fora do catálogo local.

    O fallback usa a mesma fonte já utilizada pelo garimpo de FIIs e faz uma
    única requisição por ranking. Falha de fonte vira ausência de dados; nunca
    aprova um ativo sem os três indicadores exigidos.
    """
    if not tickers:
        return {}
    try:
        import io
        import pandas as pd
        import requests
        from modules.utils import converter_numero

        resposta = requests.get(
            "https://fundamentus.com.br/fii_resultado.php",
            headers={"User-Agent": "robo-financeiro/2.0"},
            timeout=20,
        )
        resposta.raise_for_status()
        tabela = pd.read_html(io.StringIO(resposta.text), decimal=",", thousands=".")[0]
        tabela["Papel"] = tabela["Papel"].astype(str).str.strip().str.upper()
        tabela = tabela.set_index("Papel")
        wanted = {str(t).upper() for t in tickers}
        indicadores = {}
        for ticker, linha in tabela.iterrows():
            ticker = str(ticker).upper()
            if ticker not in wanted:
                continue
            indicadores[ticker] = {
                "pvp": converter_numero(linha.get("P/VP")),
                "dy": converter_numero(linha.get("Dividend Yield")),
                "liquidez": converter_numero(linha.get("Liquidez")),
                "vacancia": converter_numero(linha.get("Vacância Média")),
            }
        return indicadores
    except Exception:
        return {}


def _buscar_indicadores_acao_fundamentus(tickers):
    """Busca fundamentos das ações novas em uma única tabela pública."""
    if not tickers:
        return {}
    try:
        import io
        import pandas as pd
        import requests
        from modules.utils import converter_numero

        resposta = requests.get(
            "https://fundamentus.com.br/resultado.php",
            headers={"User-Agent": "robo-financeiro/2.0"},
            timeout=20,
        )
        resposta.raise_for_status()
        tabela = pd.read_html(io.StringIO(resposta.text), decimal=",", thousands=".")[0]
        tabela["Papel"] = tabela["Papel"].astype(str).str.strip().str.upper()
        tabela = tabela.set_index("Papel")
        wanted = {str(t).upper() for t in tickers}
        indicadores = {}
        for ticker, linha in tabela.iterrows():
            ticker = str(ticker).upper()
            if ticker not in wanted:
                continue
            indicadores[ticker] = {
                "pl": converter_numero(linha.get("P/L")),
                "pvp": converter_numero(linha.get("P/VP")),
                "dy": converter_numero(linha.get("Div.Yield")),
                "roe": converter_numero(linha.get("ROE")),
                "liquidez": converter_numero(linha.get("Liq.2meses")),
            }
        return indicadores
    except Exception:
        return {}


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
    faltantes_acoes = {
        evento["ticker"].upper()
        for evento in eventos
        if evento["classe"] == "ACAO" and evento["ticker"].upper() not in analisadas
    }
    for ticker, dados in _buscar_indicadores_acao_fundamentus(faltantes_acoes).items():
        valores = [dados.get(chave) for chave in ("pl", "pvp", "dy", "roe", "liquidez")]
        if any(valor is None for valor in valores):
            continue
        analisadas.add(ticker)
        from modules.relatorio_mercado import eh_oportunidade_acao
        if eh_oportunidade_acao(*valores, ticker=ticker, filtros=FILTROS_FIXOS["acao"]):
            aprovadas.add(ticker)
    fiis_avaliados = set()
    for ticker, pvp, dy, liquidez in fiis:
        ticker = str(ticker).upper()
        if None in (pvp, dy, liquidez):
            continue
        fiis_avaliados.add(ticker)
        if eh_oportunidade_fii(pvp, dy, liquidez, filtros=FILTROS_FIXOS["fii"]):
            aprovadas.add(ticker)
    # O mercado amplo contém FIIs que ainda não chegaram à planilha local.
    # Consulta única à tabela pública evita transformar cada ticker em uma
    # chamada externa e mantém a brapi exclusivamente para cotações.
    faltantes = {
        evento["ticker"].upper()
        for evento in eventos
        if evento["classe"] == "FII" and evento["ticker"].upper() not in fiis_avaliados
    }
    for ticker, dados in _buscar_indicadores_fii_fundamentus(faltantes).items():
        pvp, dy, liquidez = dados.get("pvp"), dados.get("dy"), dados.get("liquidez")
        if None in (pvp, dy, liquidez):
            continue
        fiis_avaliados.add(ticker)
        if eh_oportunidade_fii(pvp, dy, liquidez, dados.get("vacancia"), FILTROS_FIXOS["fii"]):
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

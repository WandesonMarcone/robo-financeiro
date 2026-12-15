"""Reaproveita a triagem existente antes de entregar movimentos do mercado amplo."""
from __future__ import annotations

import math
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import inspect, text

# Pisos de qualidade por volume/preço para ETF/BDR: fonte única da
# verdade em services/limites_qualidade_mercado.py (mesmos valores e
# nomes da PR #165, que os usa no importar). Este módulo e
# scripts/mercado_amplo_eod.py importam os mesmos objetos — nunca
# redefinir aqui (tests/test_limites_qualidade_mercado.py trava isso).
from services.limites_qualidade_mercado import (
    JANELA_MEDIA_VOLUME_DIAS,
    PRECO_MINIMO_INSTRUMENTO,
    VOLUME_MINIMO_BDR,
    VOLUME_MINIMO_ETF,
)


def _medias_volume_recente(sessao, tickers):
    """Volume financeiro médio diário dos últimos pregões, por ticker.

    Uma consulta só, sobre os últimos JANELA_MEDIA_VOLUME_DIAS dias com
    carga em mercado_cotacoes_eod — o pregão de hoje já está gravado quando
    o Radar roda (o importar das 02:00 precede o diário das 02:15). Ticker
    sem linha no período não aparece no retorno: quem chama usa o volume
    do dia, se o evento o trouxer, ou reprova por falta de dados.
    """
    linhas = sessao.execute(text(
        "SELECT ticker, volume_financeiro_estimado FROM mercado_cotacoes_eod "
        "WHERE classe IN ('ETF', 'BDR') AND data_referencia IN ("
        "SELECT DISTINCT data_referencia FROM mercado_cotacoes_eod "
        "ORDER BY data_referencia DESC LIMIT :janela)"),
        {"janela": JANELA_MEDIA_VOLUME_DIAS}).all()
    somas = {}
    for ticker, volume in linhas:
        ticker = str(ticker).upper()
        if ticker not in tickers or volume is None:
            continue
        soma, dias = somas.get(ticker, (Decimal(0), 0))
        somas[ticker] = (soma + Decimal(str(volume)), dias + 1)
    return {ticker: soma / dias for ticker, (soma, dias) in somas.items()}


def _numero_para_auditoria(valor):
    """Normaliza um indicador vindo do banco para float serializável.

    O Neon devolve colunas ``numeric`` como ``Decimal`` e o ``json.dumps``
    da auditoria (``services/oportunidades_auditaveis.py``) não serializa
    Decimal — foi a causa da falha do ranking diário de 05/12/2026
    (``TypeError: Object of type Decimal is not JSON serializable``).
    None continua None; texto (ex.: segmento) segue como está; NaN e
    infinito viram None (dado ausente).
    """
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (Decimal, int, float)):
        numero = float(valor)
        return numero if math.isfinite(numero) else None
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return valor
    return numero if math.isfinite(numero) else None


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
                "imoveis": converter_numero(linha.get("Qtd de imóveis", linha.get("Qtd. imóveis"))),
                "segmento": str(linha.get("Segmento") or "").strip() or None,
                "inadimplencia": None,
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


def _motivos_fii(indicadores, filtros, *, vacancia_como_criterio=False):
    """Marca cada indicador do FII pelo critério dele, não pelo geral.

    Mesmas regras de ``eh_oportunidade_fii`` (modules/relatorio_mercado),
    avaliadas uma a uma para a auditoria e a mensagem: pvp na faixa,
    dy >= dy_min (escala percentual quando o valor vem >= 1), liquidez
    >= liquidez_min e, só no caminho que a entrega à seleção (fallback
    Fundamentus), vacância <= vacancia_max. Indicador sem critério de
    aprovação (inadimplência, imóveis, segmento — e a vacância no
    snapshot local, que não entra na seleção) é INFORMATIVO quando
    preenchido e SEM_DADO quando ausente: estar preenchido nunca vira
    "aprovado". A elegibilidade geral continua sendo a de
    ``eh_oportunidade_fii``; aqui só a marcação por indicador muda.
    """
    filtros = filtros or {}
    motivos = []
    for chave in ("pvp", "dy", "liquidez", "vacancia",
                  "inadimplencia", "imoveis", "segmento"):
        valor = indicadores.get(chave)
        if valor is None or valor == "":
            motivos.append({"criterio": chave, "resultado": "SEM_DADO",
                            "valor": valor})
            continue
        if chave in {"inadimplencia", "imoveis", "segmento"} or (
                chave == "vacancia" and not vacancia_como_criterio):
            motivos.append({"criterio": chave, "resultado": "INFORMATIVO",
                            "valor": valor})
            continue
        try:
            numero = float(valor)
        except (TypeError, ValueError):
            motivos.append({"criterio": chave, "resultado": "REPROVADO",
                            "valor": valor})
            continue
        if chave == "pvp":
            ok = (math.isfinite(numero) and numero > 0
                  and filtros.get("pvp_min", 0) <= numero
                  <= filtros.get("pvp_max", 1.05))
        elif chave == "dy":
            dy_min = filtros.get("dy_min", 0.09)
            if dy_min < 1 and numero >= 1:
                dy_min = dy_min * 100
            ok = math.isfinite(numero) and numero >= 0 and numero >= dy_min
        elif chave == "liquidez":
            liq_min = filtros.get("liquidez_min")
            ok = liq_min is None or (
                math.isfinite(numero) and numero >= liq_min)
            if liq_min is None:
                motivos.append({"criterio": chave,
                                "resultado": "INFORMATIVO", "valor": valor})
                continue
        else:  # vacancia como critério (fallback Fundamentus)
            vac_max = filtros.get("vacancia_max")
            if vac_max is None:
                motivos.append({"criterio": chave,
                                "resultado": "INFORMATIVO", "valor": valor})
                continue
            ok = math.isfinite(numero) and 0 <= numero <= vac_max
        motivos.append({"criterio": chave,
                        "resultado": "APROVADO" if ok else "REPROVADO",
                        "valor": valor})
    return motivos


def filtrar_por_oportunidade(sessao, eventos, referencia):
    """Mantém a auditoria de preços intacta e entrega apenas ativos qualificados.

    Ações usam a última triagem auditável do garimpo. FIIs reutilizam os
    indicadores persistidos e a mesma função de seleção do garimpo. Ausência
    de fundamentos recentes nunca equivale a aprovação. ETFs e BDRs não têm
    fundamentos: o movimento acima do limite é o sinal, mas só vira alerta
    com liquidez — volume financeiro médio dos últimos 5 pregões >= piso da
    classe (R$ 10M ETF, R$ 20M BDR) e preço >= R$ 1,00. Se a consulta de
    volume falhar, o critério obrigatório fica não verificado e o ativo
    NÃO é aprovado só pelo movimento (falha fechado, como a ausência de
    fundamentos): fica fora do alerta e conta como sem_dados.
    """
    from config import FILTROS_FIXOS
    from modules.relatorio_mercado import eh_oportunidade_fii

    if not eventos:
        return [], {"aprovados": 0, "reprovados": 0, "sem_dados": 0}
    inicio = referencia - timedelta(days=7)
    colunas_triagem = {
        coluna["name"] for coluna in inspect(sessao.get_bind()).get_columns(
            "oportunidades_triagem"
        )
    }
    campos_detalhe = (
        "criterios,motivos"
        if {"criterios", "motivos"}.issubset(colunas_triagem)
        else "NULL AS criterios,NULL AS motivos"
    )
    acoes = sessao.execute(text(f"""
        SELECT ticker,elegivel,criterios,motivos FROM (
            SELECT ticker,elegivel,{campos_detalhe},ROW_NUMBER() OVER
                (PARTITION BY ticker ORDER BY referencia_em DESC, criado_em DESC) AS pos
            FROM oportunidades_triagem
            WHERE classe='ACAO' AND fonte='TRIAGEM_MERCADO'
              AND referencia_em BETWEEN :inicio AND :referencia
        ) triagem WHERE pos=1
    """), {"inicio": inicio, "referencia": referencia}).all()
    colunas_snapshot = {
        coluna["name"] for coluna in inspect(sessao.get_bind()).get_columns(
            "snapshots_fiis"
        )
    }
    campo_qtd_imoveis = (
        "s.qtd_imoveis" if "qtd_imoveis" in colunas_snapshot else "NULL"
    )
    fiis = sessao.execute(text(f"""
        SELECT ticker,pvp,dy,liquidez,qtd_imoveis FROM (
            SELECT a.ticker,s.pvp,s.dy,s.liquidez,
                   {campo_qtd_imoveis} AS qtd_imoveis,ROW_NUMBER() OVER
                (PARTITION BY a.ticker ORDER BY s.data_referencia DESC, s.id DESC) AS pos
            FROM snapshots_fiis s JOIN ativos a ON a.id=s.ativo_id
            WHERE s.data_referencia BETWEEN :inicio AND :referencia
        ) indicadores WHERE pos=1
    """), {"inicio": inicio, "referencia": referencia}).all()
    from services.oportunidades_auditaveis import registrar, motivos_acao
    aprovadas = {str(row[0]).upper() for row in acoes if row[1]}
    analisadas = {str(row[0]).upper() for row in acoes}
    detalhes = {str(t): {"indicadores": c or {}, "motivos": m or []}
                for t, _, c, m in acoes}
    faltantes_acoes = {
        evento["ticker"].upper()
        for evento in eventos
        if evento["classe"] == "ACAO" and evento["ticker"].upper() not in analisadas
    }
    for ticker, dados in _buscar_indicadores_acao_fundamentus(faltantes_acoes).items():
        valores = [dados.get(chave) for chave in ("pl", "pvp", "dy", "roe", "liquidez")]
        indicadores = dict(zip(("pl", "pvp", "dy", "roe", "liquidez"), valores))
        criterios, motivos = motivos_acao(*valores, FILTROS_FIXOS["acao"])
        from modules.relatorio_mercado import eh_oportunidade_acao
        elegivel = all(v is not None for v in valores) and eh_oportunidade_acao(
            *valores, ticker=ticker, filtros=FILTROS_FIXOS["acao"])
        registrar(sessao, ticker, "ACAO", referencia, elegivel, indicadores, motivos,
                  sum(m.get("resultado") == "APROVADO" for m in motivos))
        analisadas.add(ticker)
        detalhes[ticker] = {"indicadores": indicadores, "motivos": motivos}
        if elegivel:
            aprovadas.add(ticker)
    fiis_avaliados = set()
    for ticker, pvp, dy, liquidez, qtd_imoveis in fiis:
        ticker = str(ticker).upper()
        # Valores do Neon chegam como Decimal (colunas numeric): normalizar
        # aqui para que motivos/critérios serializem no jsonb da auditoria.
        pvp = _numero_para_auditoria(pvp)
        dy = _numero_para_auditoria(dy)
        liquidez = _numero_para_auditoria(liquidez)
        qtd_imoveis = _numero_para_auditoria(qtd_imoveis)
        indicadores = {"pvp": pvp, "dy": dy, "liquidez": liquidez,
                       "vacancia": None, "inadimplencia": None,
                       "imoveis": qtd_imoveis, "segmento": None}
        completo = None not in (pvp, dy, liquidez)
        elegivel = completo and eh_oportunidade_fii(
            pvp, dy, liquidez, filtros=FILTROS_FIXOS["fii"])
        motivos = _motivos_fii(indicadores, FILTROS_FIXOS["fii"])
        if completo:
            fiis_avaliados.add(ticker)
        registrar(sessao, ticker, "FII", referencia, elegivel, indicadores, motivos,
                  sum(m["resultado"] == "APROVADO" for m in motivos))
        detalhes[ticker] = {"indicadores": indicadores, "motivos": motivos}
        if elegivel:
            aprovadas.add(ticker)
    # O mercado amplo contém FIIs que ainda não chegaram à planilha local.
    # Consulta única à tabela pública evita transformar cada ticker em uma
    # chamada externa e mantém a brapi exclusivamente para cotações.
    faltantes = {
        evento["ticker"].upper()
        for evento in eventos
        if evento["classe"] == "FII"
    }
    for ticker, dados in _buscar_indicadores_fii_fundamentus(faltantes).items():
        pvp, dy, liquidez = dados.get("pvp"), dados.get("dy"), dados.get("liquidez")
        indicadores = {k: dados.get(k) for k in
                       ("pvp", "dy", "liquidez", "vacancia", "inadimplencia", "imoveis", "segmento")}
        completo = None not in (pvp, dy, liquidez)
        elegivel = completo and eh_oportunidade_fii(
            pvp, dy, liquidez, dados.get("vacancia"), FILTROS_FIXOS["fii"])
        motivos = _motivos_fii(indicadores, FILTROS_FIXOS["fii"],
                               vacancia_como_criterio=True)
        registrar(sessao, ticker, "FII", referencia, elegivel, indicadores, motivos,
                  sum(m.get("resultado") == "APROVADO" for m in motivos))
        detalhes[ticker] = {"indicadores": indicadores, "motivos": motivos}
        if completo:
            fiis_avaliados.add(ticker)
        if elegivel:
            aprovadas.add(ticker)
    # ETFs e BDRs não têm fundamentos (sem P/VP, DY, PL...): o movimento
    # acima do limite é o sinal, mas só vira alerta com liquidez — volume
    # financeiro médio dos últimos 5 pregões >= piso da classe (R$ 10M ETF,
    # R$ 20M BDR) e preço >= R$ 1,00. Sem a consulta de volume (falha), o
    # critério obrigatório fica não verificado e o ativo NÃO aprova só
    # pelo movimento: fica fora do alerta (sem_dados), com log — a
    # triagem não morre, mas também não entrega o que não verificou.
    internacionais_avaliados = set()
    internacionais = [evento for evento in eventos
                      if evento["classe"] in {"ETF", "BDR"}]
    medias = None
    if internacionais:
        try:
            medias = _medias_volume_recente(
                sessao, {evento["ticker"].upper() for evento in internacionais})
        except Exception as exc:
            print(f"⚠️ Filtro de volume do Radar indisponível ({type(exc).__name__}); "
                  f"ETF/BDR não aprovados (liquidez não verificada).")
            medias = None
    pisos = {"ETF": Decimal(str(VOLUME_MINIMO_ETF)),
             "BDR": Decimal(str(VOLUME_MINIMO_BDR))}
    preco_minimo = Decimal(str(PRECO_MINIMO_INSTRUMENTO))
    for evento in internacionais:
        ticker = evento["ticker"].upper()
        variacao = _numero_para_auditoria(evento.get("variacao"))
        if medias is None:
            # Falha fechado: sem a consulta de volume, liquidez é critério
            # obrigatório não verificado — não aprova só pelo movimento.
            # O preço, conhecido, segue avaliado pelo critério dele.
            preco = Decimal(str(evento.get("preco_atual") or 0))
            preco_ok = preco >= preco_minimo
            indicadores = {"variacao": variacao, "volume_medio": None,
                           "preco": _numero_para_auditoria(preco)}
            motivos = [
                {"criterio": "movimento", "resultado": "APROVADO",
                 "valor": variacao},
                {"criterio": "volume", "resultado": "SEM_DADO",
                 "valor": None},
                {"criterio": "preco",
                 "resultado": "APROVADO" if preco_ok else "REPROVADO",
                 "valor": _numero_para_auditoria(preco)},
            ]
            elegivel = False
        else:
            volume_medio = medias.get(ticker)
            if volume_medio is None:
                # Sem histórico no EOD: usa o volume do dia, se o evento o trouxer.
                volume_medio = Decimal(str(evento.get("volume") or 0))
            preco = Decimal(str(evento.get("preco_atual") or 0))
            volume_ok = volume_medio >= pisos[evento["classe"]]
            preco_ok = preco >= preco_minimo
            elegivel = volume_ok and preco_ok
            indicadores = {"variacao": variacao,
                           "volume_medio": _numero_para_auditoria(volume_medio),
                           "preco": _numero_para_auditoria(preco)}
            motivos = [
                {"criterio": "movimento", "resultado": "APROVADO", "valor": variacao},
                {"criterio": "volume",
                 "resultado": "APROVADO" if volume_ok else "REPROVADO",
                 "valor": _numero_para_auditoria(volume_medio)},
                {"criterio": "preco",
                 "resultado": "APROVADO" if preco_ok else "REPROVADO",
                 "valor": _numero_para_auditoria(preco)},
            ]
        registrar(sessao, ticker, evento["classe"], referencia, elegivel,
                  indicadores, motivos,
                  sum(m.get("resultado") == "APROVADO" for m in motivos))
        detalhes[ticker] = {"indicadores": indicadores, "motivos": motivos}
        if medias is not None:
            # Com a consulta de volume fora do ar o ativo não foi
            # avaliado por completo: conta como sem_dados, não reprovado.
            internacionais_avaliados.add(ticker)
        if elegivel:
            aprovadas.add(ticker)
    # Every event is audit logged, including missing fundamentals.
    for evento in eventos:
        ticker, classe = evento["ticker"].upper(), evento["classe"]
        avaliados = (analisadas if classe == "ACAO" else
                     fiis_avaliados if classe == "FII" else
                     internacionais_avaliados)
        if ticker not in avaliados and ticker not in detalhes:
            if classe == "ACAO":
                indicadores = {"pl": None, "pvp": None, "dy": None, "roe": None, "liquidez": None}
            elif classe == "FII":
                indicadores = {"pvp": None, "dy": None, "liquidez": None, "vacancia": None,
                               "inadimplencia": None, "imoveis": None, "segmento": None}
            else:
                indicadores = {"variacao": None}
            motivos = [{"criterio": chave, "resultado": "SEM_DADO"} for chave in indicadores]
            registrar(sessao, ticker, classe, referencia, False, indicadores, motivos, 0)
            detalhes[ticker] = {"indicadores": indicadores, "motivos": motivos}
    contagem = Counter()
    resultado = []
    for evento in eventos:
        ticker = evento["ticker"].upper()
        avaliados = (analisadas if evento["classe"] == "ACAO" else
                     fiis_avaliados if evento["classe"] == "FII" else
                     internacionais_avaliados)
        detalhe = detalhes.get(ticker, {})
        evento["indicadores"] = detalhe.get("indicadores", {})
        evento["criterios_aprovados"] = [m.get("criterio") for m in detalhe.get("motivos", [])
                                         if m.get("resultado") == "APROVADO"]
        if ticker in aprovadas:
            resultado.append(evento)
            contagem["aprovados"] += 1
        elif ticker in avaliados:
            contagem["reprovados"] += 1
        else:
            contagem["sem_dados"] += 1
    return resultado, {chave: contagem[chave] for chave in ("aprovados", "reprovados", "sem_dados")}

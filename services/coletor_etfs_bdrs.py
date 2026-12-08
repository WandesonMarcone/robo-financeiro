"""Coleta auditável para instrumentos cotados de várias classes.

O fechamento negociado na B3 é obtido por fonte complementar de mercado;
documentos, composição e dados fundamentais oficiais entram somente quando a
fonte oficial foi identificada. Assim o painel nunca chama um número de
"oficial" quando ele não é.
"""
from __future__ import annotations

from datetime import datetime
import os

from sqlalchemy import text


# Lista inicial deliberadamente pequena. Ela dá cobertura aos principais tipos
# de exposição sem transformar o robô em um rastreador indiscriminado de toda a
# B3. Metadados já preenchidos manualmente não são sobrescritos pelo cadastro.
TIPOS_INSTRUMENTO_MERCADO = frozenset({"ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"})
TIPOS_COM_PLANILHA = frozenset({"ETF", "BDR"})


BASE_INICIAL_INSTRUMENTOS = (
    {"ticker": "BOVA11", "tipo": "ETF", "nome": "iShares Ibovespa Fundo de Índice", "externo": "IBOV", "indice": "Ibovespa", "gestora": "BlackRock"},
    {"ticker": "IVVB11", "tipo": "ETF", "nome": "iShares S&P 500 Fundo de Investimento", "externo": "IVV", "indice": "S&P 500", "gestora": "BlackRock"},
    {"ticker": "SMAL11", "tipo": "ETF", "nome": "iShares BM&FBovespa Small Cap Fundo de Índice", "externo": "EWZS", "indice": "Índice Small Cap (SMLL)", "gestora": "BlackRock"},
    {"ticker": "XFIX11", "tipo": "ETF", "nome": "Trend ETF IFIX Fundo de Índice", "externo": "IFIX", "indice": "IFIX", "gestora": "XP Asset"},
    {"ticker": "GOLD11", "tipo": "ETF", "nome": "Trend ETF LBMA Ouro", "externo": "GOLD", "indice": "LBMA Gold Price", "gestora": "XP Asset"},
    {"ticker": "HMRN31", "tipo": "BDR", "nome": "Homerun Resources Inc.", "externo": "HMR", "indice": None, "gestora": None},
    {"ticker": "BTCBRL", "tipo": "CRIPTO", "nome": "Bitcoin em reais", "externo": "BTC-USD", "yahoo": "BTC-USD", "indice": None, "gestora": None},
    {"ticker": "ETHBRL", "tipo": "CRIPTO", "nome": "Ethereum em reais", "externo": "ETH-USD", "yahoo": "ETH-USD", "indice": None, "gestora": None},
    {"ticker": "USDBRL", "tipo": "MOEDA", "nome": "Dólar comercial em reais", "externo": "BRL=X", "yahoo": "BRL=X", "indice": None, "gestora": None},
)


def _numero(valor):
    try:
        valor = float(valor)
        return valor if valor == valor else None
    except (TypeError, ValueError):
        return None


def registrar_instrumento(ticker, tipo, simbolo_exterior=None, session_factory=None,
                          simbolo_yahoo=None, nome=None, fonte_cadastro=None,
                          planilha=None, dados_planilha=None,
                          indice_referencia=None, gestora=None,
                          setor=None, subsetor=None, pais=None,
                          valor_mercado=None):
    """Persiste primeiro no Neon e mantém a planilha como espelho recuperável.

    Setor, categoria (subsetor), país e valor de mercado só existem no
    Neon (migration 0034): o espelho da planilha não tem colunas para
    eles e continua igual. O COALESCE no conflito nunca apaga dado já
    gravado quando o novo valor vem vazio.
    """
    ticker = str(ticker or "").strip().upper()
    tipo = str(tipo or "").strip().upper()
    if not ticker or tipo not in TIPOS_INSTRUMENTO_MERCADO:
        raise ValueError("ticker ou tipo inválido")
    yahoo = simbolo_yahoo or (f"{ticker}.SA" if tipo in TIPOS_COM_PLANILHA else simbolo_exterior or ticker)
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        row = sessao.execute(text("""
            INSERT INTO instrumentos_internacionais
                (ticker, tipo, nome, simbolo_yahoo_br, simbolo_exterior,
                 indice_referencia, gestora, fonte_cadastro,
                 setor, subsetor, pais, valor_mercado)
            VALUES (:ticker, :tipo, :nome, :yahoo, :externo, :indice, :gestora, :fonte,
                    :setor, :subsetor, :pais, :valor_mercado)
            ON CONFLICT (ticker) DO UPDATE SET tipo=EXCLUDED.tipo,
                nome=COALESCE(EXCLUDED.nome, instrumentos_internacionais.nome),
                simbolo_yahoo_br=COALESCE(EXCLUDED.simbolo_yahoo_br, instrumentos_internacionais.simbolo_yahoo_br),
                simbolo_exterior=COALESCE(EXCLUDED.simbolo_exterior, instrumentos_internacionais.simbolo_exterior),
                indice_referencia=COALESCE(EXCLUDED.indice_referencia, instrumentos_internacionais.indice_referencia),
                gestora=COALESCE(EXCLUDED.gestora, instrumentos_internacionais.gestora),
                setor=COALESCE(EXCLUDED.setor, instrumentos_internacionais.setor),
                subsetor=COALESCE(EXCLUDED.subsetor, instrumentos_internacionais.subsetor),
                pais=COALESCE(EXCLUDED.pais, instrumentos_internacionais.pais),
                valor_mercado=COALESCE(EXCLUDED.valor_mercado, instrumentos_internacionais.valor_mercado),
                ativo=TRUE, atualizado_em=NOW()
            RETURNING id, ticker, tipo
        """), {
            "ticker": ticker, "tipo": tipo, "nome": nome, "yahoo": yahoo,
            "externo": simbolo_exterior or None,
            "indice": indice_referencia, "gestora": gestora,
            "fonte": fonte_cadastro or "PAINEL_TELEGRAM",
            "setor": setor, "subsetor": subsetor, "pais": pais,
            "valor_mercado": valor_mercado,
        }).mappings().one()
        sessao.commit()
        registro = dict(row)
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()

    # O espelho não pode desfazer o cadastro central por indisponibilidade ou
    # quota do Sheets. A sincronização em lote posterior parte do Neon e
    # recompõe a linha pendente.
    try:
        from services.planilha_instrumentos import gravar_instrumento_planilha
        espelho = gravar_instrumento_planilha(
            tipo,
            {
                "ticker": ticker,
                "nome": nome,
                "indice_referencia": indice_referencia,
                "fonte": fonte_cadastro or "CADASTRO_MANUAL",
                **(dados_planilha or {}),
            },
            planilha=planilha,
        )
        registro["espelho_planilha"] = "OK"
        registro["planilha"] = espelho
    except Exception as exc:
        registro["espelho_planilha"] = "PENDENTE"
        registro["erro_espelho"] = type(exc).__name__
    return registro


def cadastrar_base_inicial(session_factory=None):
    """Registra a seleção inicial de ETFs e o BDR solicitado.

    Não dispara coleta: o chamador decide quando executar a primeira busca,
    mantendo a operação previsível e auditável.
    """
    cadastrados = []
    for item in BASE_INICIAL_INSTRUMENTOS:
        registrar_instrumento(
            item["ticker"], item["tipo"],
            simbolo_exterior=item.get("externo"),
            simbolo_yahoo=item.get("yahoo") or f"{item['ticker']}.SA",
            nome=item.get("nome"), indice_referencia=item.get("indice"),
            gestora=item.get("gestora"), fonte_cadastro="BASE_INICIAL_SISTEMA",
            session_factory=session_factory,
        )
        cadastrados.append(item["ticker"])
    return {
        "cadastrados": cadastrados, "quantidade": len(cadastrados),
        "ordem_persistencia": "NEON_ANTES_PLANILHA",
    }


def _upsert_metrica(sessao, instrumento_id, chave, valor, unidade, fonte, qualidade="COMPLEMENTAR"):
    numerico = _numero(valor)
    texto_valor = None if numerico is not None else (str(valor)[:1000] if valor not in (None, "") else None)
    if numerico is None and texto_valor is None:
        return
    sessao.execute(text("""
        INSERT INTO metricas_instrumentos_internacionais
          (instrumento_id,chave,valor_numerico,valor_texto,unidade,fonte,qualidade_fonte,referencia_em,atualizado_em)
        VALUES (:id,:chave,:numero,:texto,:unidade,:fonte,:qualidade,NOW(),NOW())
        ON CONFLICT (instrumento_id,chave) DO UPDATE SET
          valor_numerico=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.valor_numerico ELSE EXCLUDED.valor_numerico END,
          valor_texto=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.valor_texto ELSE EXCLUDED.valor_texto END,
          unidade=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.unidade ELSE EXCLUDED.unidade END,
          fonte=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.fonte ELSE EXCLUDED.fonte END,
          qualidade_fonte=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.qualidade_fonte ELSE EXCLUDED.qualidade_fonte END,
          referencia_em=CASE WHEN metricas_instrumentos_internacionais.bloqueado THEN metricas_instrumentos_internacionais.referencia_em ELSE EXCLUDED.referencia_em END,
          atualizado_em=NOW()
    """), {"id": instrumento_id, "chave": chave, "numero": numerico, "texto": texto_valor,
             "unidade": unidade, "fonte": fonte, "qualidade": qualidade})


def _coletar_sec(sessao, instrumento):
    """Busca fatos XBRL apenas quando um CIK foi cadastrado explicitamente."""
    cik = str(instrumento.get("sec_cik") or "").strip()
    agente = (os.getenv("SEC_EDGAR_USER_AGENT") or "").strip()
    if not cik or not agente:
        return 0
    import requests
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json"
    resposta = requests.get(url, headers={"User-Agent": agente, "Accept-Encoding": "gzip, deflate"}, timeout=30)
    resposta.raise_for_status()
    fatos = resposta.json().get("facts", {}).get("us-gaap", {})
    mapa = {"RevenueFromContractWithCustomerExcludingAssessedTax": ("receita", "USD"),
            "Revenues": ("receita", "USD"), "NetIncomeLoss": ("lucro_liquido", "USD"),
            "Assets": ("ativos", "USD"), "Liabilities": ("passivos", "USD"),
            "CashAndCashEquivalentsAtCarryingValue": ("caixa", "USD"),
            "LongTermDebtCurrent": ("divida_curto_prazo", "USD"),
            "LongTermDebtNoncurrent": ("divida_longo_prazo", "USD"),
            "NetCashProvidedByUsedInOperatingActivities": ("fluxo_caixa_operacional", "USD")}
    gravadas = 0
    for tag, (chave, unidade) in mapa.items():
        unidades = fatos.get(tag, {}).get("units", {}).get("USD", [])
        candidatos = [x for x in unidades if x.get("form") in {"10-K", "10-Q"} and x.get("val") is not None]
        if candidatos:
            ultimo = max(candidatos, key=lambda x: x.get("filed", ""))
            _upsert_metrica(sessao, instrumento["id"], chave, ultimo["val"], unidade, "SEC/EDGAR", "OFICIAL")
            gravadas += 1
    return gravadas


def _faltam_dados_cadastro(instrumento, ticker):
    """True quando nome/setor/categoria/país/valor de mercado precisam
    ser completados. Só vale para ETF/BDR. Nome igual ao ticker conta
    como ausente: a lista da Brapi grava o próprio ticker como nome."""
    if str(instrumento.get("tipo") or "").upper() not in {"ETF", "BDR"}:
        return False
    nome = str(instrumento.get("nome") or "").strip()
    if not nome or nome.upper() == ticker:
        return True
    return any(instrumento.get(campo) in (None, "")
               for campo in ("setor", "subsetor", "pais", "valor_mercado"))


def coletar_instrumento(ticker, tipo=None, simbolo_exterior=None, session_factory=None,
                        espelhar_planilha=True):
    """Grava preço histórico e métricas calculáveis, com origem explícita."""
    ticker = str(ticker or "").strip().upper()
    if tipo:
        registrar_instrumento(ticker, tipo, simbolo_exterior, session_factory=session_factory)
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        instrumento = sessao.execute(text("SELECT * FROM instrumentos_internacionais WHERE ticker=:ticker AND ativo=TRUE"), {"ticker": ticker}).mappings().first()
        if not instrumento:
            raise ValueError("instrumento não cadastrado")
        import yfinance as yf
        simbolo = instrumento["simbolo_yahoo_br"] or f"{ticker}.SA"
        papel = yf.Ticker(simbolo)
        historico = papel.history(period="1y", interval="1d", auto_adjust=False)
        if historico is None or historico.empty:
            raise RuntimeError("COTACAO_NAO_DISPONIVEL")
        convertido_brl = instrumento["tipo"] == "CRIPTO" and str(simbolo).upper().endswith("-USD")
        if convertido_brl:
            cambio = yf.Ticker("BRL=X").history(period="1y", interval="1d", auto_adjust=False)
            if cambio is None or cambio.empty:
                raise RuntimeError("CAMBIO_USD_BRL_NAO_DISPONIVEL")
            fator = cambio["Close"].reindex(historico.index, method="ffill")
            for coluna in ("Open", "High", "Low", "Close"):
                historico[coluna] = historico[coluna] * fator
            historico = historico.dropna(subset=["Close"])
            if historico.empty:
                raise RuntimeError("CONVERSAO_CRIPTO_BRL_SEM_INTERSECAO")
        ultimo = historico.iloc[-1]
        data_ref = historico.index[-1].to_pydatetime().replace(tzinfo=None)
        fechamento = _numero(ultimo.get("Close")); anterior = _numero(historico.iloc[-2].get("Close")) if len(historico) > 1 else None
        variacao = ((fechamento / anterior) - 1) * 100 if fechamento and anterior else None
        fechamentos = historico["Close"].dropna()
        retornos = fechamentos.pct_change().dropna()
        volatilidade = retornos.tail(30).std() * (252 ** .5) * 100 if len(retornos) else None
        volume_medio = historico["Volume"].tail(30).mean() if len(fechamentos) else None
        liquidez_media = (historico["Close"] * historico["Volume"]).tail(30).mean() if len(fechamentos) else None
        distancia_maxima = ((fechamentos.iloc[-1] / fechamentos.max()) - 1) * 100 if len(fechamentos) else None
        retorno_periodo = ((fechamentos.iloc[-1] / fechamentos.iloc[0]) - 1) * 100 if len(fechamentos) >= 20 else None
        info = papel.get_info() or {}
        # Enriquecimento do cadastro é responsabilidade da captura: a
        # coleta noturna visita cada instrumento em rodízio e completa
        # os descritivos que faltam com o que o Yahoo já devolveu nesta
        # mesma chamada (sem custo extra de rede). A Brapi não é
        # consultada aqui: a cota gratuita é de 1.000 requisições/mês e
        # a noturna visita 120 instrumentos por noite. Falha de
        # enriquecimento nunca quebra a coleta de preços.
        enriquecidos = {}
        try:
            if _faltam_dados_cadastro(instrumento, ticker):
                from services.nomes_internacionais import enriquecer_dados
                enriquecidos = enriquecer_dados(
                    ticker, instrumento["tipo"], token=None,
                    consultar_info_yahoo=lambda _t: info,
                )
        except Exception as exc:
            print(f"Enriquecimento de {ticker} ignorado ({type(exc).__name__}); coleta segue.")
        campos = {"patrimonio_ou_market_cap": (info.get("totalAssets") or info.get("marketCap"), "BRL"),
                  "dividend_yield": (info.get("dividendYield"), "%"), "p_l": (info.get("trailingPE"), "x"),
                  "p_vp": (info.get("priceToBook"), "x"), "roe": (info.get("returnOnEquity"), "%"),
                  "margem_lucro": (info.get("profitMargins"), "%"), "divida_total": (info.get("totalDebt"), "moeda da fonte"),
                  "caixa": (info.get("totalCash"), "moeda da fonte"), "ev_ebitda": (info.get("enterpriseToEbitda"), "x")}
        nome = info.get("longName") or info.get("shortName") or instrumento.get("nome")

        sessao.execute(text("""
          INSERT INTO observacoes_instrumentos_internacionais
            (instrumento_id,referencia_em,abertura,maxima,minima,fechamento,volume,variacao_percentual,fonte,qualidade_fonte)
          VALUES (:id,:data,:abertura,:maxima,:minima,:fechamento,:volume,:variacao,'YAHOO_FINANCE','COMPLEMENTAR')
          ON CONFLICT (instrumento_id,referencia_em) DO UPDATE SET abertura=EXCLUDED.abertura,maxima=EXCLUDED.maxima,
          minima=EXCLUDED.minima,fechamento=EXCLUDED.fechamento,volume=EXCLUDED.volume,variacao_percentual=EXCLUDED.variacao_percentual,
          fonte=EXCLUDED.fonte,qualidade_fonte=EXCLUDED.qualidade_fonte,coletado_em=NOW()
        """), {"id":instrumento["id"], "data":data_ref, "abertura":_numero(ultimo.get("Open")), "maxima":_numero(ultimo.get("High")),
                  "minima":_numero(ultimo.get("Low")), "fechamento":fechamento, "volume":int(_numero(ultimo.get("Volume")) or 0), "variacao":variacao})
        if volatilidade is not None:
            _upsert_metrica(sessao, instrumento["id"], "volatilidade_30d", volatilidade, "% a.a.", "CALCULO_PROPRIO")
        if len(fechamentos):
            queda = (fechamentos / fechamentos.cummax() - 1).min() * 100
            _upsert_metrica(sessao, instrumento["id"], "max_drawdown_1a", queda, "%", "CALCULO_PROPRIO")
            _upsert_metrica(sessao, instrumento["id"], "volume_medio_30d", volume_medio, "ações/dia", "YAHOO_FINANCE")
            _upsert_metrica(sessao, instrumento["id"], "liquidez_media_30d_brl", liquidez_media, "BRL/dia", "YAHOO_FINANCE")
            _upsert_metrica(sessao, instrumento["id"], "distancia_maxima_1a", distancia_maxima, "%", "CALCULO_PROPRIO")
            if retorno_periodo is not None:
                _upsert_metrica(sessao, instrumento["id"], "retorno_periodo_coletado", retorno_periodo, "%", "CALCULO_PROPRIO")
        for chave, (valor, unidade) in campos.items():
            if chave in {"dividend_yield", "roe", "margem_lucro"} and _numero(valor) is not None:
                valor = float(valor) * 100
            _upsert_metrica(sessao, instrumento["id"], chave, valor, unidade, "YAHOO_FINANCE", "COMPLEMENTAR")
        # Escrever uma vez: só preenche descritivo ausente. O nome só é
        # trocado quando o guardado é nulo ou igual ao ticker; setor,
        # categoria, país e valor de mercado só quando estão nulos. Uma
        # segunda visita com valores diferentes do Yahoo não altera o
        # que já foi gravado.
        nome_cadastro = enriquecidos.get("nome") or nome
        if not nome_cadastro or str(nome_cadastro).strip().upper() == ticker:
            nome_cadastro = None
        sessao.execute(text("""
            UPDATE instrumentos_internacionais SET
                nome=CASE WHEN nome IS NULL OR UPPER(TRIM(nome))=:ticker
                          THEN COALESCE(:nome,nome) ELSE nome END,
                moeda_origem=COALESCE(:moeda,moeda_origem),
                setor=COALESCE(setor,:setor), subsetor=COALESCE(subsetor,:subsetor),
                pais=COALESCE(pais,:pais), valor_mercado=COALESCE(valor_mercado,:valor_mercado),
                atualizado_em=NOW() WHERE id=:id"""),
            {"id": instrumento["id"], "ticker": ticker, "nome": nome_cadastro,
             "moeda": "BRL" if convertido_brl else info.get("currency"),
             "setor": enriquecidos.get("setor"), "subsetor": enriquecidos.get("subsetor"),
             "pais": enriquecidos.get("pais"), "valor_mercado": enriquecidos.get("valor_mercado")})
        oficiais = _coletar_sec(sessao, instrumento) if instrumento["tipo"] == "BDR" else 0
        sessao.commit()
        # A sincronização do Sheets é feita uma vez por classe ao final do
        # lote, reduzindo leituras/escritas repetidas e respeitando a cota.
        espelho = "PENDENTE" if espelhar_planilha else "AGUARDANDO_LOTE"
        if espelhar_planilha:
            try:
                sincronizar_instrumentos_planilha(instrumento["tipo"], session_factory=session_factory)
                espelho = "OK"
            except Exception as exc:
                print(f"Cotação {ticker} persistida no Neon; espelho Sheets pendente ({type(exc).__name__}).")
        return {
            "ticker": ticker, "tipo": instrumento["tipo"],
            "referencia": data_ref.date().isoformat(), "preco": fechamento,
            "variacao": variacao,
            "metricas": len([v for v, _ in campos.values() if v is not None]),
            "oficiais_sec": oficiais,
            "espelho_planilha": espelho,
        }
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()


COLUNAS_PLANILHA_INSTRUMENTOS = (
    "TICKER", "NOME", "PREÇO", "VAR. DIA", "ÍNDICE / REFERÊNCIA",
    "LIQUIDEZ MÉDIA 30D", "VOLUME MÉDIO 30D", "DISTÂNCIA MÁXIMA 12M",
    "VOLATILIDADE 30D", "RETORNO COLETADO", "DY", "P/L", "P/VP",
    "FONTE", "DATA REFERÊNCIA", "ATUALIZADO EM",
)


def sincronizar_instrumentos_planilha(tipo, session_factory=None):
    """Espelha a última coleta de uma classe em BD_ETFs ou BD_BDRs.

    A planilha é uma visão operacional, como BD_Acoes/BD_FIIs; o Neon segue
    sendo a fonte auditável. A rotina atualiza por ticker, nunca apaga linhas
    manuais existentes e só declara sucesso quando há fechamento válido.
    """
    tipo = str(tipo or "").upper()
    if not tipo:
        resultados = [sincronizar_instrumentos_planilha(classe, session_factory) for classe in TIPOS_INSTRUMENTO_MERCADO]
        return {"abas": resultados, "gravadas": sum(item["gravadas"] for item in resultados)}
    from services.planilha_instrumentos import ABAS_POR_TIPO, abrir_planilha_instrumentos
    if tipo not in ABAS_POR_TIPO:
        raise ValueError("tipo de instrumento sem aba operacional")
    from atualizador_documentos import SessionDB

    sessao = session_factory() if session_factory else SessionDB()
    try:
        linhas = sessao.execute(text("""
          WITH ultima AS (
            SELECT DISTINCT ON (instrumento_id) instrumento_id, referencia_em,
                   fechamento, variacao_percentual, fonte
            FROM observacoes_instrumentos_internacionais
            ORDER BY instrumento_id, referencia_em DESC
          ), metricas AS (
            SELECT instrumento_id,
              MAX(valor_numerico) FILTER (WHERE chave='liquidez_media_30d_brl') AS liquidez,
              MAX(valor_numerico) FILTER (WHERE chave='volume_medio_30d') AS volume,
              MAX(valor_numerico) FILTER (WHERE chave='distancia_maxima_1a') AS distancia,
              MAX(valor_numerico) FILTER (WHERE chave='volatilidade_30d') AS volatilidade,
              MAX(valor_numerico) FILTER (WHERE chave='retorno_periodo_coletado') AS retorno,
              MAX(valor_numerico) FILTER (WHERE chave='dividend_yield') AS dy,
              MAX(valor_numerico) FILTER (WHERE chave='p_l') AS pl,
              MAX(valor_numerico) FILTER (WHERE chave='p_vp') AS pvp
            FROM metricas_instrumentos_internacionais GROUP BY instrumento_id
          )
          SELECT i.ticker,i.nome,i.indice_referencia,u.fechamento,u.variacao_percentual,
                 u.referencia_em,u.fonte,m.liquidez,m.volume,m.distancia,m.volatilidade,
                 m.retorno,m.dy,m.pl,m.pvp
          FROM instrumentos_internacionais i
          LEFT JOIN ultima u ON u.instrumento_id=i.id
          LEFT JOIN metricas m ON m.instrumento_id=i.id
          WHERE i.ativo=TRUE AND i.tipo=:tipo ORDER BY i.ticker
        """), {"tipo": tipo}).mappings().all()
    finally:
        sessao.close()

    aba_nome = ABAS_POR_TIPO[tipo]
    aba, existentes = abrir_planilha_instrumentos(tipo)
    por_ticker = {str(linha[0]).strip().upper(): indice + 1 for indice, linha in enumerate(existentes[1:]) if linha and linha[0].strip()}
    agora = datetime.now().astimezone().strftime("%d/%m/%Y %H:%M")
    atualizacoes = []
    proxima_linha = len(existentes) + 1
    def valor_planilha(valor):
        numero = _numero(valor)
        return numero if numero is not None else (valor or "—")
    for item in linhas:
        ticker = item["ticker"]
        referencia = item["referencia_em"]
        linha = [
            ticker, item["nome"] or "—", valor_planilha(item["fechamento"]), valor_planilha(item["variacao_percentual"]),
            item["indice_referencia"] or "—", valor_planilha(item["liquidez"]), valor_planilha(item["volume"]),
            valor_planilha(item["distancia"]), valor_planilha(item["volatilidade"]), valor_planilha(item["retorno"]), valor_planilha(item["dy"]),
            valor_planilha(item["pl"]), valor_planilha(item["pvp"]), (item["fonte"] or "YAHOO_FINANCE"),
            referencia.date().isoformat() if referencia else "—", agora if item["fechamento"] is not None else "SEM COTAÇÃO",
        ]
        numero_linha = por_ticker.get(ticker)
        if numero_linha:
            atualizacoes.append({"range": f"A{numero_linha}:P{numero_linha}", "values": [linha]})
        else:
            atualizacoes.append({"range": f"A{proxima_linha}:P{proxima_linha}", "values": [linha]})
            proxima_linha += 1
    if atualizacoes:
        from modules.resiliencia_planilha import executar_com_retentativa
        if proxima_linha - 1 > aba.row_count:
            executar_com_retentativa(
                lambda: aba.add_rows(max(500, proxima_linha - 1 - aba.row_count)),
                f"Expansão da aba {aba_nome}",
            )
        executar_com_retentativa(
            lambda: aba.batch_update(atualizacoes, value_input_option="USER_ENTERED"),
            f"Sincronização em lote da aba {aba_nome}",
        )
    return {"aba": aba_nome, "linhas": len(linhas), "gravadas": len(atualizacoes)}


def coletar_instrumentos_ativos(limite=30, tipo=None, session_factory=None):
    """Atualiza uma classe cotada por vez ou todas em uma única rodada.

    O limite continua intencionalmente baixo para proteger a fonte e o job;
    classes diferentes não disputam a mesma fila ou relatório de término.
    """
    tipo = str(tipo or "").strip().upper()
    if tipo and tipo not in TIPOS_INSTRUMENTO_MERCADO:
        raise ValueError("tipo de instrumento inválido")
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        tickers = [r[0] for r in sessao.execute(text("""
            SELECT ticker FROM instrumentos_internacionais
            WHERE ativo=TRUE AND (:tipo='' OR tipo=:tipo)
            ORDER BY atualizado_em NULLS FIRST, ticker LIMIT :limite
        """), {"limite": max(1, min(int(limite), 60)), "tipo": tipo}).all()]
    finally:
        sessao.close()
    resultado = {"tipo": tipo or "TODOS", "processados": 0, "falhas": [], "ativos": []}
    for ticker in tickers:
        try:
            resultado["ativos"].append(coletar_instrumento(
                ticker, session_factory=session_factory, espelhar_planilha=False
            )); resultado["processados"] += 1
        except Exception as exc:
            resultado["falhas"].append({"ticker": ticker, "erro": type(exc).__name__})
    # Uma leitura e uma gravação em lote por classe. Se o espelho falhar,
    # reexecutar sincronizar_instrumentos_planilha repõe a partir do Neon.
    for classe in [tipo] if tipo else sorted({item["tipo"] for item in resultado["ativos"]}):
        try:
            sincronizar_instrumentos_planilha(classe, session_factory=session_factory)
        except Exception as exc:
            resultado["falhas"].append({"classe": classe, "erro": "ESPELHO_PLANILHA_PENDENTE",
                                        "causa": type(exc).__name__})
    resultado["ordem_persistencia"] = "NEON_ANTES_PLANILHA"
    return resultado


def listar_instrumentos_telegram(limite=20, session_factory=None):
    """Resumo curto para o menu Telegram, sem disparar nova coleta."""
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT i.ticker, i.tipo, i.nome, o.fechamento, o.variacao_percentual, o.referencia_em
            FROM instrumentos_internacionais i
            LEFT JOIN LATERAL (
                SELECT fechamento, variacao_percentual, referencia_em
                FROM observacoes_instrumentos_internacionais
                WHERE instrumento_id=i.id
                ORDER BY referencia_em DESC LIMIT 1
            ) o ON TRUE
            WHERE i.ativo=TRUE
            ORDER BY i.tipo, i.ticker
            LIMIT :limite
        """), {"limite": max(1, min(int(limite), 30))}).mappings().all()
    finally:
        sessao.close()
    if not linhas:
        return "📭 Ainda não há instrumentos de mercado cadastrados para consulta."
    texto = ["🌐 *Instrumentos de mercado acompanhados*"]
    for item in linhas:
        preco = f"R$ {float(item['fechamento']):.2f}" if item["fechamento"] is not None else "sem cotação"
        variacao = f" · {float(item['variacao_percentual']):+.2f}%" if item["variacao_percentual"] is not None else ""
        referencia = str(item["referencia_em"] or "")[:10]
        texto.append(f"• *{item['ticker']}* ({item['tipo']}): {preco}{variacao}{f' · {referencia}' if referencia else ''}")
    texto.append("\nDados de fechamento e indicadores; documentos só se aplicam às classes que os publicam.")
    return "\n".join(texto)


def listar_instrumentos_menu(tipo, session_factory=None):
    """Dados curtos para os botões de ETF/BDR do Telegram."""
    tipo = str(tipo or "").upper()
    if tipo not in {"ETF", "BDR"}:
        raise ValueError("tipo inválido")
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        return [dict(item) for item in sessao.execute(text("""
            SELECT i.ticker, i.tipo, i.nome, o.fechamento
            FROM instrumentos_internacionais i
            LEFT JOIN LATERAL (
                SELECT fechamento FROM observacoes_instrumentos_internacionais
                WHERE instrumento_id=i.id ORDER BY referencia_em DESC LIMIT 1
            ) o ON TRUE
            WHERE i.ativo=TRUE AND i.tipo=:tipo
            ORDER BY i.ticker
        """), {"tipo": tipo}).mappings().all()]
    finally:
        sessao.close()


def detalhe_instrumento_menu(ticker, session_factory=None):
    """Ficha auditável para o Telegram, sem consultar fontes externas."""
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        item = sessao.execute(text("""
            SELECT i.id,i.ticker,i.tipo,i.nome,i.indice_referencia,i.gestora,
                   i.simbolo_exterior,i.moeda_origem,o.fechamento,o.variacao_percentual,
                   o.referencia_em,o.fonte,o.qualidade_fonte
            FROM instrumentos_internacionais i
            LEFT JOIN LATERAL (
                SELECT fechamento,variacao_percentual,referencia_em,fonte,qualidade_fonte
                FROM observacoes_instrumentos_internacionais
                WHERE instrumento_id=i.id ORDER BY referencia_em DESC LIMIT 1
            ) o ON TRUE WHERE i.ticker=:ticker AND i.ativo=TRUE
        """), {"ticker": str(ticker or "").upper()}).mappings().first()
        if not item:
            return None, []
        metricas = sessao.execute(text("""
            SELECT chave,valor_numerico,valor_texto,unidade,fonte,qualidade_fonte
            FROM metricas_instrumentos_internacionais
            WHERE instrumento_id=:id
            ORDER BY CASE chave
              WHEN 'liquidez_media_30d_brl' THEN 1
              WHEN 'volume_medio_30d' THEN 2
              WHEN 'distancia_maxima_1a' THEN 3
              WHEN 'volatilidade_30d' THEN 4
              WHEN 'retorno_periodo_coletado' THEN 5
              WHEN 'dividend_yield' THEN 6
              WHEN 'p_l' THEN 7
              WHEN 'p_vp' THEN 8
              WHEN 'roe' THEN 9
              WHEN 'margem_lucro' THEN 10
              WHEN 'patrimonio_ou_market_cap' THEN 11
              ELSE 99 END, chave
            LIMIT 16
        """), {"id": item["id"]}).mappings().all()
        return dict(item), [dict(metrica) for metrica in metricas]
    finally:
        sessao.close()


def avaliar_oportunidade_instrumento(item):
    """Aplica critérios próprios por classe; nunca equivale a recomendação."""
    tipo = str(item.get("tipo") or "").upper()
    liquidez = _numero(item.get("liquidez_media_30d_brl"))
    distancia = _numero(item.get("distancia_maxima_1a"))
    volatilidade = _numero(item.get("volatilidade_30d"))
    variacao = _numero(item.get("variacao_percentual"))
    if tipo not in TIPOS_INSTRUMENTO_MERCADO or distancia is None:
        return None
    if tipo == "CRIPTO":
        limite = _numero(os.getenv("ALERTA_CRIPTO_VARIACAO_PCT")) or 4.0
        if distancia > -10 and (variacao is None or abs(variacao) < limite):
            return None
        pontuacao = min(abs(distancia) / 5, 6) + min(abs(variacao or 0) / 2, 4)
        return {"score": round(pontuacao, 2), "motivos": [
            f"{abs(distancia):.1f}% abaixo da máxima do período coletado",
            (f"alta expressiva de {variacao:+.2f}%" if variacao is not None and variacao > 0
             else f"queda expressiva de {variacao:+.2f}%" if variacao is not None
             else "oscilação relevante no período"),
        ]}
    if tipo == "MOEDA":
        limite = _numero(os.getenv("ALERTA_MOEDA_VARIACAO_PCT")) or 0.75
        if variacao is None or abs(variacao) < limite:
            return None
        return {"score": round(abs(variacao) * 2, 2), "motivos": [
            f"{'alta' if variacao > 0 else 'queda'} cambial de {variacao:+.2f}%",
            "sinal cambial para monitoramento da carteira",
        ]}
    if tipo not in {"ETF", "BDR"} or liquidez is None:
        return None
    piso_liquidez = 100_000 if tipo == "ETF" else 30_000
    queda_minima = -7 if tipo == "ETF" else -12
    teto_volatilidade = 60 if tipo == "ETF" else 75
    if liquidez < piso_liquidez or distancia > queda_minima:
        return None
    if volatilidade is not None and volatilidade > teto_volatilidade:
        return None
    # Mais desconto até a máxima e mais liquidez aumentam a prioridade, mas
    # não substituem análise do índice/empresa e dos riscos específicos.
    pontuacao = min(abs(distancia) / 4, 6) + min(liquidez / 500_000, 3)
    return {"score": round(pontuacao, 2), "motivos": [
        f"{abs(distancia):.1f}% abaixo da máxima do período coletado",
        f"liquidez média de R$ {liquidez:,.0f}/dia",
    ]}


def listar_oportunidades_instrumentos(tipo=None, limite=8, session_factory=None):
    """Lista candidatos com dados suficientes e origem explícita."""
    from atualizador_documentos import SessionDB
    sessao = session_factory() if session_factory else SessionDB()
    try:
        linhas = sessao.execute(text("""
          WITH ultima AS (
            SELECT DISTINCT ON (instrumento_id) instrumento_id, referencia_em, fechamento, variacao_percentual
            FROM observacoes_instrumentos_internacionais
            ORDER BY instrumento_id, referencia_em DESC
          ), metricas AS (
            SELECT instrumento_id,
              MAX(valor_numerico) FILTER (WHERE chave='liquidez_media_30d_brl') AS liquidez_media_30d_brl,
              MAX(valor_numerico) FILTER (WHERE chave='distancia_maxima_1a') AS distancia_maxima_1a,
              MAX(valor_numerico) FILTER (WHERE chave='volatilidade_30d') AS volatilidade_30d
            FROM metricas_instrumentos_internacionais GROUP BY instrumento_id
          )
          SELECT i.ticker,i.tipo,i.nome,i.indice_referencia,u.referencia_em,u.fechamento,u.variacao_percentual,
                 m.liquidez_media_30d_brl,m.distancia_maxima_1a,m.volatilidade_30d
          FROM instrumentos_internacionais i
          JOIN ultima u ON u.instrumento_id=i.id
          LEFT JOIN metricas m ON m.instrumento_id=i.id
          WHERE i.ativo=TRUE AND (:tipo='' OR i.tipo=:tipo)
            AND u.referencia_em >= NOW() - INTERVAL '10 days'
        """), {"tipo": str(tipo or "").upper()}).mappings().all()
        candidatos = []
        for linha in linhas:
            item = dict(linha)
            avaliacao = avaliar_oportunidade_instrumento(item)
            if avaliacao:
                candidatos.append({**item, **avaliacao})
        candidatos.sort(key=lambda x: x["score"], reverse=True)
        return candidatos[:max(1, min(int(limite), 20))]
    finally:
        sessao.close()

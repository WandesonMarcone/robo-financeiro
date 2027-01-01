"""Coleta curta de distribuições e desdobramentos para a Carteira.

Yahoo é tratado como fonte complementar. Ele não distingue com segurança JCP,
dividendo e rendimento de FII; por isso a API publica ``DISTRIBUICAO`` sem
inventar uma classificação fiscal. Uma fonte oficial poderá refinar o registro
mantendo o mesmo contrato.
"""
from __future__ import annotations

from base64 import b64encode
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from hashlib import sha256
import json
import math
import re
import time

import requests
from sqlalchemy import text

from modules.identidade_fiis import identidade_fii_verificada, tickers_fiis_vigentes


ABAS_UNIVERSO = {
    "ACAO": "BD_Acoes",
    "FII": "BD_FIIs",
    "ETF": "BD_ETFs",
    "BDR": "BD_BDRs",
}


def _id(*partes) -> str:
    bruto = "|".join(str(parte) for parte in partes)
    return sha256(bruto.encode("utf-8")).hexdigest()


def listar_universo_planilha(planilha=None, referencia=None):
    if planilha is None:
        import config
        from modules.utils import conectar_gspread

        planilha = conectar_gspread().open_by_url(config.SPREADSHEET_URL)
    universo = {}
    for classe, aba_nome in ABAS_UNIVERSO.items():
        linhas = planilha.worksheet(aba_nome).get_all_values()
        universo[classe] = sorted({
            str(linha[0]).strip().upper()
            for linha in linhas[1:]
            if linha and str(linha[0]).strip()
        })
    universo['FII'] = sorted(tickers_fiis_vigentes(universo['FII'], referencia))
    return universo


def selecionar_lote(tickers, limite, hoje=None, prioritarios=None):
    """Gira a base diariamente para cobrir todos sem uma carga maciça.

    Reserva pelo menos metade do lote à rotação geral, mesmo quando
    muitos tickers nunca pagaram proventos. A prioridade também gira.
    Com capacidade unitária, alterna entre prioridade e base geral.
    """
    tickers = list(tickers or [])
    if not tickers:
        return []
    limite = max(1, min(int(limite), len(tickers)))
    hoje = hoje or datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    dia = hoje.toordinal() - 1
    prioritarios = sorted({str(t).strip().upper() for t in (prioritarios or [])} & set(tickers))
    if not prioritarios:
        geral = limite
        inicio = (dia * geral) % len(tickers)
    elif limite == 1:
        if dia % 2 == 1:
            return [prioritarios[(dia // 2) % len(prioritarios)]]
        geral = 1
        inicio = (dia // 2) % len(tickers)
    else:
        geral = (limite + 1) // 2
        inicio = (dia * geral) % len(tickers)
    rotacao = [tickers[(inicio + indice) % len(tickers)] for indice in range(len(tickers))]
    garantidos = rotacao[:geral]
    lote = []
    vagas = limite - geral
    if prioritarios and vagas:
        inicio_prioridade = (dia * vagas) % len(prioritarios)
        candidatos = prioritarios[inicio_prioridade:] + prioritarios[:inicio_prioridade]
        lote = [t for t in candidatos if t not in garantidos][:vagas]
    lote.extend(garantidos)
    for ticker in rotacao:
        if len(lote) >= limite:
            break
        if ticker not in lote:
            lote.append(ticker)
    return lote


def _tickers_com_proventos(session_factory):
    """Tickers que já têm provento gravado, por classe (somente leitura).

    Falha na leitura devolve None: a coleta cai para a rotação pura em vez
    de bloquear por causa da priorização.
    """
    sessao = session_factory()
    try:
        linhas = sessao.execute(text(
            "SELECT DISTINCT classe, upper(ticker) AS ticker FROM proventos_ativos"
        )).mappings().all()
    except Exception:
        return None
    finally:
        sessao.close()
    cobertos = {}
    for linha in linhas:
        cobertos.setdefault(str(linha["classe"]).strip().upper(), set()).add(
            str(linha["ticker"]).strip().upper()
        )
    return cobertos


_B3_PROXY = "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall"


class IdentidadeB3NaoResolvida(RuntimeError):
    """O catálogo não comprovou uma identidade para o código informado."""


def _data_oficial(valor):
    """Converte somente datas explícitas devolvidas pela fonte oficial."""
    if isinstance(valor, date):
        return valor
    texto = str(valor or "").strip()
    for formato in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto[:10], formato).date()
        except ValueError:
            continue
    return None


def _b3_url(metodo, parametros):
    serializado = json.dumps(parametros, separators=(",", ":"), ensure_ascii=False)
    token = b64encode(serializado.encode("utf-8")).decode("ascii")
    return f"{_B3_PROXY}/{metodo}/{token}"


def _b3_json(metodo, parametros, http_get=requests.get):
    for tentativa in range(2):
        try:
            resposta = http_get(
                _b3_url(metodo, parametros),
                headers={"Accept": "application/json", "User-Agent": "robo-financeiro/2.0"},
                timeout=20,
            )
            if getattr(resposta, "status_code", None) not in (502, 503, 504) or tentativa:
                break
        except (requests.Timeout, requests.ConnectionError):
            if tentativa:
                raise
        time.sleep(2)
    try:
        if hasattr(resposta, "raise_for_status"):
            resposta.raise_for_status()
        elif int(getattr(resposta, "status_code", 200)) >= 400:
            raise RuntimeError(f"B3_HTTP_{resposta.status_code}")
    except (requests.RequestException, RuntimeError) as exc:
        # Preserve apenas metadados de diagnóstico, sem corpo/URL da resposta.
        exc.b3_metodo = metodo
        exc.b3_status_http = getattr(resposta, "status_code", None)
        raise
    dados = resposta.json()
    if isinstance(dados, str):
        try:
            dados = json.loads(dados)
        except ValueError as exc:
            raise RuntimeError("B3_RESPOSTA_INVALIDA") from exc
    if not isinstance(dados, (dict, list)):
        raise RuntimeError("B3_RESPOSTA_INVALIDA")
    return dados


def extrair_proventos_oficiais_b3(ticker, http_get=requests.get, classe="ACAO"):
    """Resolve na B3 o ISIN do ticker e consulta as datas de pagamento."""
    ticker = str(ticker or "").upper().strip()
    emissor = re.sub(r"\d+$", "", ticker)
    catalogo = _b3_json("GetInitialCompanies", {
        "language": "pt-br", "pageNumber": 1, "pageSize": 20, "company": emissor,
    }, http_get=http_get)
    if not isinstance(catalogo, dict):
        raise RuntimeError("B3_CATALOGO_FORMATO_INESPERADO")
    empresa = next((item for item in catalogo.get("results", [])
                    if str(item.get("issuingCompany") or "").upper() == emissor), None)
    if not empresa or not empresa.get("codeCVM"):
        raise IdentidadeB3NaoResolvida("B3_EMISSOR_NAO_ENCONTRADO")

    detalhe = _b3_json("GetDetail", {
        "codeCVM": str(empresa["codeCVM"]), "language": "pt-br",
    }, http_get=http_get)
    if not isinstance(detalhe, dict):
        raise RuntimeError("B3_DETALHE_FORMATO_INESPERADO")
    isins = {
        str(item["isin"]).strip().upper()
        for item in detalhe.get("otherCodes", [])
        if str(item.get("code") or "").strip().upper() == ticker and item.get("isin")
    }
    if len(isins) != 1:
        raise IdentidadeB3NaoResolvida("B3_ISIN_NAO_RESOLVIDO")

    metodo = "GetListedSupplementCompany"
    parametros = {"issuingCompany": emissor, "language": "pt-br"}
    suplementos = _b3_json(metodo, parametros, http_get=http_get)
    if not isinstance(suplementos, list):
        raise RuntimeError("B3_SUPLEMENTO_FORMATO_INESPERADO")
    isin = next(iter(isins))
    url_fonte = _b3_url(metodo, parametros)
    oficiais = []
    for suplemento in suplementos:
        if str(suplemento.get("code") or "").strip().upper() != emissor:
            continue
        for item in suplemento.get("cashDividends") or []:
            if str(item.get("isinCode") or "").strip().upper() != isin:
                continue
            pagamento = _data_oficial(item.get("paymentDate"))
            try:
                taxa = item["rate"]
                if isinstance(taxa, str) and "," in taxa:
                    taxa = taxa.replace(".", "").replace(",", ".")
                valor = float(taxa)
            except (KeyError, TypeError, ValueError):
                continue
            if not pagamento or not math.isfinite(valor) or valor <= 0:
                continue
            oficiais.append({
                "ticker": ticker, "classe": str(classe or "ACAO").upper(), "isin": isin,
                "data_com": _data_oficial(item.get("lastDatePrior")),
                "data_pagamento": pagamento, "valor_unitario": valor,
                "tipo_original": str(item.get("label") or "PROVENTO"),
                "fonte": "B3_LISTED_COMPANIES", "url_fonte": url_fonte,
            })
    return oficiais


def _chave_oficial(item):
    return _id(item["ticker"], item["classe"], item.get("isin") or "", item.get("data_com") or "", item["data_pagamento"],
               f"{float(item['valor_unitario']):.10f}", item["fonte"])


def conciliar_pagamentos_b3(sessao, ticker, http_get=requests.get, oficiais=None, classe="ACAO", desde=None):
    """Associa pagamento oficial a um único evento complementar compatível."""
    resultado = {"consultados": 0, "confirmados": 0, "pendentes": 0, "pendentes_fora_janela": 0, "conflitos": 0, "datas": {}}
    classe = str(classe or "ACAO").upper()
    oficiais = extrair_proventos_oficiais_b3(ticker, http_get=http_get, classe=classe) if oficiais is None else oficiais
    for oficial in oficiais:
        resultado["consultados"] += 1
        chave = _chave_oficial(oficial)
        candidatos = []
        if oficial.get("data_com"):
            candidatos = sessao.execute(text("""
                SELECT id, identificador, data_pagamento FROM proventos_ativos
                WHERE ticker=:ticker AND classe=:classe
                  AND data_ex >= :data_com AND data_ex <= :limite
                  AND ABS(valor_unitario - :valor) <= :tolerancia
                ORDER BY id FOR UPDATE
            """), {
                "ticker": oficial["ticker"], "classe": classe, "data_com": oficial["data_com"],
                "limite": oficial["data_com"] + timedelta(days=7), "valor": oficial["valor_unitario"],
                "tolerancia": max(0.00000001, abs(oficial["valor_unitario"]) * 0.00001),
            }).mappings().all()
        status = "CONFIRMADO" if len(candidatos) == 1 else "CONFLITO" if len(candidatos) > 1 else "PENDENTE_DATA_EX"
        provento_id = candidatos[0]["id"] if len(candidatos) == 1 else None
        detalhe = None if status == "CONFIRMADO" else ("Mais de um evento complementar compatível." if candidatos else "Aguardando data-ex compatível.")
        if status == "CONFIRMADO" and candidatos[0]["data_pagamento"] not in (None, oficial["data_pagamento"]):
            status = "CONFLITO"
            provento_id = None
            detalhe = "Já existe uma data de pagamento divergente para o evento."
        sessao.execute(text("""
            INSERT INTO conciliacoes_proventos_oficiais
              (chave,ticker,classe,isin,data_com,data_pagamento,tipo_original,valor_unitario,fonte,url_fonte,status,provento_id,detalhe)
            VALUES (:chave,:ticker,:classe,:isin,:data_com,:data_pagamento,:tipo_original,:valor_unitario,:fonte,:url_fonte,:status,:provento_id,:detalhe)
            ON CONFLICT (chave) DO UPDATE SET status=EXCLUDED.status, provento_id=EXCLUDED.provento_id,
              detalhe=EXCLUDED.detalhe, atualizado_em=NOW()
        """), {**oficial, "chave": chave, "status": status, "provento_id": provento_id, "detalhe": detalhe})
        if status == "CONFIRMADO":
            identificador = candidatos[0]["identificador"]
            sessao.execute(text("""
                UPDATE proventos_ativos SET data_pagamento=:pagamento, fonte='B3_LISTED_COMPANIES',
                  qualidade_fonte='OFICIAL_B3', atualizado_em=NOW() WHERE id=:id
            """), {"pagamento": oficial["data_pagamento"], "id": provento_id})
            resultado["confirmados"] += 1
            resultado["datas"][identificador] = oficial["data_pagamento"]
        elif status == "CONFLITO":
            resultado["conflitos"] += 1
        elif desde is not None and oficial.get("data_com") and oficial["data_com"] < desde:
            # Oficial antigo, fora da janela coletada: o Yahoo desta rodada
            # nunca o traria, entao nao e pendencia da rodada (senao toda
            # rodada termina PARCIAL para sempre).
            resultado["pendentes_fora_janela"] += 1
        else:
            resultado["pendentes"] += 1
    return resultado


def extrair_eventos_yahoo(ticker, classe, papel, desde, ate, tentativas=2, espera_retentativa=3):
    """Consulta o Yahoo novamente antes de registrar uma falha pontual."""
    for tentativa in range(max(1, int(tentativas))):
        try:
            historico = papel.history(
                start=desde.isoformat(), end=(ate + timedelta(days=1)).isoformat(),
                interval="1d", auto_adjust=False, actions=True,
            )
            if historico is None or historico.empty:
                raise RuntimeError("YAHOO_HISTORICO_VAZIO")
            break
        except Exception:
            if tentativa + 1 >= max(1, int(tentativas)):
                raise
            time.sleep(float(espera_retentativa) * (tentativa + 1))
    proventos, eventos = [], []
    for indice, linha in historico.iterrows():
        referencia = indice.date() if hasattr(indice, "date") else date.fromisoformat(str(indice)[:10])
        distribuicao = float(linha.get("Dividends") or 0)
        ganho_capital = float(linha.get("Capital Gains") or 0)
        desdobramento = float(linha.get("Stock Splits") or 0)
        for tipo, valor in (("DISTRIBUICAO", distribuicao), ("GANHO_CAPITAL", ganho_capital)):
            if valor > 0:
                proventos.append({
                    "identificador": _id(ticker, classe, referencia, tipo, f"{valor:.8f}", "YAHOO_FINANCE"),
                    "ticker": ticker, "classe": classe, "data_ex": referencia,
                    "data_pagamento": None, "tipo": tipo, "valor_unitario": valor,
                    "moeda": "BRL", "fonte": "YAHOO_FINANCE",
                    "qualidade_fonte": "COMPLEMENTAR",
                })
        if desdobramento > 0:
            eventos.append({
                "identificador": _id(ticker, classe, referencia, "DESDOBRAMENTO_OU_GRUPAMENTO", f"{desdobramento:.8f}", "YAHOO_FINANCE"),
                "ticker": ticker, "classe": classe, "data_referencia": referencia,
                "tipo": "DESDOBRAMENTO_OU_GRUPAMENTO", "fator": desdobramento,
                "descricao": "Fator informado pela fonte; confirmar natureza no evento oficial.",
                "fonte": "YAHOO_FINANCE", "qualidade_fonte": "COMPLEMENTAR",
            })
    return proventos, eventos


def _persistir(sessao, proventos, eventos):
    for item in proventos:
        gravado = sessao.execute(text("""
            INSERT INTO proventos_ativos
              (identificador,ticker,classe,data_ex,data_pagamento,tipo,valor_unitario,moeda,fonte,qualidade_fonte)
            VALUES (:identificador,:ticker,:classe,:data_ex,:data_pagamento,:tipo,:valor_unitario,:moeda,:fonte,:qualidade_fonte)
            ON CONFLICT (identificador) DO UPDATE SET
              data_pagamento=COALESCE(EXCLUDED.data_pagamento,proventos_ativos.data_pagamento),
              valor_unitario=EXCLUDED.valor_unitario,
              fonte=CASE WHEN proventos_ativos.qualidade_fonte='OFICIAL_B3'
                         THEN proventos_ativos.fonte ELSE EXCLUDED.fonte END,
              qualidade_fonte=CASE WHEN proventos_ativos.qualidade_fonte='OFICIAL_B3'
                                   THEN proventos_ativos.qualidade_fonte ELSE EXCLUDED.qualidade_fonte END,
              atualizado_em=NOW()
            RETURNING data_pagamento, fonte, qualidade_fonte
        """), item).mappings().one()
        item.update(gravado)
    for item in eventos:
        sessao.execute(text("""
            INSERT INTO eventos_corporativos_ativos
              (identificador,ticker,classe,data_referencia,tipo,fator,descricao,fonte,qualidade_fonte)
            VALUES (:identificador,:ticker,:classe,:data_referencia,:tipo,:fator,:descricao,:fonte,:qualidade_fonte)
            ON CONFLICT (identificador) DO UPDATE SET
              fator=EXCLUDED.fator,descricao=EXCLUDED.descricao,fonte=EXCLUDED.fonte,
              qualidade_fonte=EXCLUDED.qualidade_fonte,atualizado_em=NOW()
        """), item)


def coletar_proventos_eventos(limite_por_classe=20, janela_dias=75, pausa_segundos=1,
                              planilha=None, session_factory=None, ticker_factory=None,
                              hoje=None, b3_fetcher=extrair_proventos_oficiais_b3):
    """Coleta e confirma Neon; depois espelha o lote no Sheets."""
    hoje = hoje or datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    janela_dias = max(30, min(int(janela_dias), 120))
    desde = hoje - timedelta(days=janela_dias)
    universo = listar_universo_planilha(planilha=planilha, referencia=hoje)
    if ticker_factory is None:
        import yfinance as yf
        ticker_factory = yf.Ticker
    if session_factory is None:
        from atualizador_documentos import SessionDB
        session_factory = SessionDB
    from services.planilha_eventos_mercado import gravar_eventos_planilha

    resultado = {"processados": 0, "proventos": 0, "eventos": 0, "sem_eventos": 0,
                 "prioritarios_no_lote": 0, "sem_eventos_inconclusivos": 0,
                 "consultas_yahoo_ok": 0, "consultas_b3_ok": 0,
                 "falhas": [], "janela_dias": janela_dias,
                 "ordem_persistencia": "NEON_ANTES_PLANILHA",
                 "pagamentos_oficiais": {"confirmados": 0, "pendentes": 0, "pendentes_fora_janela": 0, "conflitos": 0},
                 "b3_pulada_apos_falhas": 0}
    proventos_espelho, eventos_espelho, tickers_espelho = [], [], []
    cobertos = _tickers_com_proventos(session_factory)
    falhas_b3_seguidas = 0
    b3_indisponivel = False
    for classe, tickers in universo.items():
        prioritarios = None
        if cobertos is not None:
            prioritarios = [t for t in tickers if t not in cobertos.get(classe, set())]
        lote = selecionar_lote(tickers, limite_por_classe, hoje=hoje,
                               prioritarios=prioritarios)
        if prioritarios:
            resultado["prioritarios_no_lote"] += len(set(lote) & set(prioritarios))
        for ticker in lote:
            try:
                desde_ticker = desde
                if classe == "FII":
                    identidade = identidade_fii_verificada(ticker)
                    if identidade and ticker == identidade[0]:
                        desde_ticker = max(desde, identidade[1])
                yahoo_ok = False
                b3_ok = classe not in {"ACAO", "BDR"}
                proventos, eventos = [], []
                try:
                    proventos, eventos = extrair_eventos_yahoo(
                        ticker, classe, ticker_factory(f"{ticker}.SA"), desde_ticker, hoje
                    )
                    yahoo_ok = True
                    resultado["consultas_yahoo_ok"] += 1
                except Exception as exc:
                    resultado["falhas"].append({
                        "ticker": ticker, "classe": classe, "erro": "CONSULTA_YAHOO_PENDENTE",
                        "causa": "HISTORICO_VAZIO" if str(exc) == "YAHOO_HISTORICO_VAZIO" else type(exc).__name__,
                    })
                pagamentos_b3 = []
                # B3 listedCompanies nao cobre fundos: FII nunca concilia
                # (0 em producao) e so gastava chamada. ETF tambem fora.
                if classe in {"ACAO", "BDR"} and b3_indisponivel:
                    resultado["b3_pulada_apos_falhas"] += 1
                elif classe in {"ACAO", "BDR"}:
                    try:
                        if b3_fetcher is extrair_proventos_oficiais_b3:
                            pagamentos_b3 = b3_fetcher(ticker, classe=classe)
                        else:
                            pagamentos_b3 = b3_fetcher(ticker)
                        falhas_b3_seguidas = 0
                        b3_ok = True
                        resultado["consultas_b3_ok"] += 1
                    except (requests.RequestException, RuntimeError) as exc:
                        status_http = getattr(exc, "b3_status_http", None)
                        if status_http is None:
                            status_http = getattr(getattr(exc, "response", None), "status_code", None)
                        # 404/400/422 isolados não demonstram indisponibilidade da B3 inteira.
                        if isinstance(exc, IdentidadeB3NaoResolvida) or status_http in (400, 404, 422):
                            falhas_b3_seguidas = 0
                        else:
                            falhas_b3_seguidas += 1
                        if status_http in (401, 403, 429) or falhas_b3_seguidas >= 3:
                            # Fonte fora do ar: nao repetir timeout de 20s em
                            # cada ticker do lote (14/12: 23 timeouts, rodada
                            # de 10 min). Yahoo ja foi coletado; a data de
                            # pagamento oficial entra na proxima rodada.
                            b3_indisponivel = True
                        resultado["falhas"].append({
                            "ticker": ticker, "classe": classe,
                            "erro": "IDENTIDADE_B3_NAO_RESOLVIDA" if isinstance(exc, IdentidadeB3NaoResolvida) else "CONSULTA_B3_PENDENTE",
                            "causa": type(exc).__name__,
                            "http_status": status_http, "etapa": getattr(exc, "b3_metodo", None),
                        })
                if not proventos and not eventos and not pagamentos_b3:
                    if yahoo_ok and b3_ok:
                        resultado["sem_eventos"] += 1
                    else:
                        resultado["sem_eventos_inconclusivos"] += 1
                    if yahoo_ok or (classe in {"ACAO", "BDR"} and b3_ok):
                        resultado["processados"] += 1
                    if pausa_segundos:
                        time.sleep(float(pausa_segundos))
                    continue
                sessao = session_factory()
                try:
                    _persistir(sessao, proventos, eventos)
                    if pagamentos_b3:
                        oficial = conciliar_pagamentos_b3(sessao, ticker, oficiais=pagamentos_b3, classe=classe, desde=desde)
                        for chave in ("confirmados", "pendentes", "pendentes_fora_janela", "conflitos"):
                            resultado["pagamentos_oficiais"][chave] += oficial[chave]
                        for item in proventos:
                            if item["identificador"] in oficial["datas"]:
                                item.update(
                                    data_pagamento=oficial["datas"][item["identificador"]],
                                    fonte="B3_LISTED_COMPANIES",
                                    qualidade_fonte="OFICIAL_B3",
                                )
                    sessao.commit()
                except Exception:
                    sessao.rollback()
                    raise
                finally:
                    sessao.close()
                proventos_espelho.extend(proventos)
                eventos_espelho.extend(eventos)
                tickers_espelho.append((ticker, classe))
                resultado["processados"] += 1
                resultado["proventos"] += len(proventos)
                resultado["eventos"] += len(eventos)
            except Exception as exc:
                resultado["falhas"].append({"ticker": ticker, "classe": classe, "erro": type(exc).__name__})
            if pausa_segundos:
                time.sleep(float(pausa_segundos))
    if proventos_espelho or eventos_espelho:
        try:
            resultado["espelho_planilha"] = gravar_eventos_planilha(
                proventos_espelho, eventos_espelho, planilha=planilha
            )
        except Exception as espelho_exc:
            for ticker, classe in tickers_espelho:
                resultado["falhas"].append({
                    "ticker": ticker, "classe": classe,
                    "erro": "ESPELHO_PLANILHA_PENDENTE",
                    "causa": type(espelho_exc).__name__,
                })
            resultado["espelho_planilha"] = {"estado": "PENDENTE"}
    return resultado

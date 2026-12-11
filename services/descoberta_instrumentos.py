"""Descoberta controlada de ETFs, BDRs e criptomoedas.

As fontes servem para localizar candidatos. Antes do cadastro, o símbolo é
validado por cotação e registrado no Neon; a planilha recebe um espelho
recuperável, sem que uma indisponibilidade temporária do Sheets descarte o
candidato qualificado.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re

import requests

from services.coletor_etfs_bdrs import registrar_instrumento
from services.limites_qualidade_mercado import (
    PRECO_MINIMO_INSTRUMENTO,
    VOLUME_MINIMO_BDR,
    VOLUME_MINIMO_ETF,
)
from services.planilha_instrumentos import listar_tickers_planilha


URL_LISTA_BRAPI = "https://brapi.dev/api/quote/list"
URL_MERCADO_CRIPTO = "https://api.coingecko.com/api/v3/coins/markets"
STABLECOINS = frozenset({"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "PYUSD"})


def _get_json(url, *, params=None, headers=None, get=requests.get):
    resposta = get(url, params=params, headers=headers or {}, timeout=35)
    resposta.raise_for_status()
    return resposta.json()


def candidatos_b3(tipo, get=requests.get):
    tipo = str(tipo or "").upper()
    if tipo not in {"ETF", "BDR"}:
        raise ValueError("tipo B3 inválido")
    subtipo = "etf" if tipo == "ETF" else "bdr"
    payload = _get_json(
        URL_LISTA_BRAPI,
        params={
            "subType": subtipo, "limit": "2000", "sortBy": "volume",
            "sortOrder": "desc",
        },
        get=get,
    )
    candidatos = []
    for item in payload.get("stocks") or []:
        ticker = str(item.get("stock") or "").strip().upper()
        if not ticker or str(item.get("subType") or "").lower() != subtipo:
            continue
        preco = item.get("close")
        volume = item.get("volume")
        if preco in (None, 0) or volume in (None, 0):
            continue
        candidatos.append({
            "ticker": ticker,
            "tipo": tipo,
            "nome": item.get("name") or ticker,
            # A lista da Brapi já traz estes campos sem custo extra; o
            # país não vem no payload e é completado pelo enriquecimento.
            "setor": item.get("sector"),
            "subsetor": item.get("subsector"),
            "valor_mercado": item.get("market_cap"),
            "simbolo_yahoo": f"{ticker}.SA",
            "dados_planilha": {
                "fechamento": preco,
                "variacao_percentual": item.get("change"),
                "volume": volume,
                "fonte": "BRAPI_LISTA_ATIVOS",
                "referencia_em": payload.get("requestedAt"),
            },
        })
    return candidatos


def candidatos_cripto(get=requests.get):
    headers = {}
    chave = (os.getenv("COINGECKO_API_KEY") or "").strip()
    if chave:
        headers["x-cg-demo-api-key"] = chave
    payload = _get_json(
        URL_MERCADO_CRIPTO,
        params={
            "vs_currency": "brl", "order": "market_cap_desc",
            "per_page": "25", "page": "1", "sparkline": "false",
        },
        headers=headers,
        get=get,
    )
    candidatos = []
    for item in payload or []:
        simbolo = str(item.get("symbol") or "").strip().upper()
        ranking = item.get("market_cap_rank")
        # A coluna ticker do catálogo aceita até 12 caracteres. Símbolos do
        # CoinGecko podem conter nomes internos com '_' (ex.: FIGR_HELOC),
        # que não são pares negociáveis no Yahoo e ainda estouram o limite ao
        # receber o sufixo BRL. Esses itens não devem entrar no catálogo.
        if (
            not re.fullmatch(r"[A-Z0-9]{2,9}", simbolo)
            or simbolo in STABLECOINS
            or not ranking
            or int(ranking) > 20
        ):
            continue
        preco = item.get("current_price")
        volume = item.get("total_volume")
        if preco in (None, 0) or not volume or float(volume) < 50_000_000:
            continue
        candidatos.append({
            "ticker": f"{simbolo}BRL",
            "tipo": "CRIPTO",
            "nome": item.get("name") or simbolo,
            "simbolo_yahoo": f"{simbolo}-USD",
            "simbolo_exterior": f"{simbolo}-USD",
            "dados_planilha": {
                "fechamento": preco,
                "variacao_percentual": item.get("price_change_percentage_24h"),
                "volume": volume,
                "fonte": "COINGECKO_MERCADO",
                "referencia_em": item.get("last_updated") or datetime.now(timezone.utc),
            },
        })
    return candidatos




def _selecionar_rodizio(candidatos, existentes, limite):
    """Retorna candidatos novos em janela rotativa por meia hora UTC."""
    existentes = set(existentes)
    novos = [item for item in candidatos if item.get("ticker") not in existentes]
    if not novos or limite <= 0:
        return []
    agora = datetime.now(timezone.utc)
    bloco = max(1, agora.hour * 2 + agora.minute // 30)
    inicio = (bloco * limite) % len(novos)
    janela = min(len(novos), max(limite * 4, limite))
    return [novos[(inicio + i) % len(novos)] for i in range(janela)]

def _tickers_cadastrados_neon(tipo, session_factory=None):
    """Todos os tickers da classe já no Neon, ativos OU desativados.

    A linha desativada (ativo=FALSE) é a lápide do enxugamento de
    2026-12-10 (só os 10 ETFs e 10 BDRs mais líquidos ficam): ela precisa
    barrar um recadastro automático, senão a descoberta reativa pelo
    upsert de registrar_instrumento (ativo=TRUE no conflito) um extra que
    foi removido de propósito da planilha. Por isso a consulta NÃO filtra
    por ativo.
    """
    from sqlalchemy import text

    if session_factory is None:
        from atualizador_documentos import SessionDB

        session_factory = SessionDB
    sessao = session_factory()
    try:
        return {str(linha[0]).upper() for linha in sessao.execute(
            text("SELECT ticker FROM instrumentos_internacionais "
                 "WHERE tipo=:tipo"),
            {"tipo": tipo}).all() if linha[0]}
    finally:
        sessao.close()


def _passa_no_piso_qualidade(tipo, item):
    """Mesmo piso do importar (PR #165) e do Radar (PR #166).

    A descoberta é um caminho de cadastro automático como os outros:
    sem o piso ela enchia o catálogo de ETF/BDR ilíquido (foi assim que
    o universo cresceu antes do enxugamento). Aqui só há o volume do
    dia da lista Brapi (quantidade negociada), então o volume
    financeiro estimado é preço x quantidade — aproximação do dia, não
    a média de 5 pregões do importar. CRIPTO tem filtro próprio em
    candidatos_cripto e não passa por aqui.
    """
    pisos = {"ETF": VOLUME_MINIMO_ETF, "BDR": VOLUME_MINIMO_BDR}
    if tipo not in pisos:
        return True
    dados = item.get("dados_planilha") or {}
    try:
        preco = float(dados.get("fechamento") or 0)
        volume_financeiro = preco * float(dados.get("volume") or 0)
    except (TypeError, ValueError):
        return False
    return (preco >= PRECO_MINIMO_INSTRUMENTO
            and volume_financeiro >= pisos[tipo])


def descobrir_e_cadastrar(tipo, limite=3, *, planilha=None, get=requests.get,
                           registrar=registrar_instrumento, enriquecer=None,
                           buscar_existentes_neon=None):
    tipo = str(tipo or "").strip().upper()
    limite = max(0, min(int(limite), 10))
    # A planilha é a lista visível, mas uma indisponibilidade transitória não
    # pode paralisar o cadastro no Neon. O upsert central impede duplicidade
    # e a próxima sincronização repõe o espelho.
    espelho_lista = "OK"
    try:
        existentes = listar_tickers_planilha(tipo, planilha=planilha)
    except Exception:
        existentes = set()
        espelho_lista = "PENDENTE"
    # O Neon é a fonte da verdade do cadastro — inclusive das lápides
    # (ativo=FALSE). Sem conseguir lê-lo, a descoberta NÃO cadastra
    # nada: registrar às cegas reativaria extras desativados pelo
    # enxugamento, porque registrar_instrumento faz ativo=TRUE no
    # conflito. Falhar fechado aqui é seguro: é um script manual e a
    # próxima execução tenta de novo.
    buscar_neon = buscar_existentes_neon or _tickers_cadastrados_neon
    try:
        existentes = existentes | {str(t).upper() for t in buscar_neon(tipo)}
    except Exception as exc:
        return {
            "tipo": tipo, "encontrados": 0, "adicionados": [],
            "falhas": [{"erro": type(exc).__name__,
                        "motivo": "cadastro do Neon indisponível; "
                                  "descoberta não cadastra sem conferir "
                                  "ativos e desativados"}],
            "ordem_persistencia": "NEON_ANTES_PLANILHA",
            "espelho_lista": espelho_lista,
            "cadastro_neon": "INDISPONIVEL",
        }
    candidatos = candidatos_cripto(get=get) if tipo == "CRIPTO" else candidatos_b3(tipo, get=get)
    ignorados_qualidade = [item["ticker"] for item in candidatos
                           if not _passa_no_piso_qualidade(tipo, item)]
    candidatos = [item for item in candidatos
                  if _passa_no_piso_qualidade(tipo, item)]
    novos = []
    falhas = []
    candidatos = _selecionar_rodizio(candidatos, existentes, limite)
    for item in candidatos:
        if item["ticker"] in existentes or len(novos) >= limite:
            continue
        try:
            # O nome da lista Brapi muitas vezes é o próprio ticker
            # (ex.: NVDC34) e o setor de ETF costuma vir nulo. Quando
            # falta nome real ou algum campo, resolve antes de gravar —
            # no máximo 3 a 10 tickers por execução, nunca o universo.
            nome_lista = item.get("nome")
            precisa_enriquecer = (
                not nome_lista or str(nome_lista).strip().upper() == item["ticker"]
                or not item.get("setor") or not item.get("subsetor")
                or item.get("valor_mercado") in (None, "")
            )
            dados_extra = {}
            if precisa_enriquecer:
                from services.nomes_internacionais import enriquecer_dados

                resolver = enriquecer or enriquecer_dados
                dados_extra = resolver(
                    item["ticker"], tipo,
                    token=(os.getenv("BRAPI_TOKEN") or "").strip() or None,
                ) or {}
            registro = registrar(
                item["ticker"], tipo,
                simbolo_exterior=item.get("simbolo_exterior"),
                simbolo_yahoo=item.get("simbolo_yahoo"),
                nome=dados_extra.get("nome") or nome_lista,
                fonte_cadastro="DESCOBERTA_AUTOMATICA",
                planilha=planilha,
                dados_planilha=item.get("dados_planilha"),
                setor=item.get("setor") or dados_extra.get("setor"),
                subsetor=item.get("subsetor") or dados_extra.get("subsetor"),
                pais=dados_extra.get("pais"),
                valor_mercado=item.get("valor_mercado") or dados_extra.get("valor_mercado"),
            )
            novos.append({"ticker": item["ticker"], "registro": registro})
            existentes.add(item["ticker"])
        except Exception as exc:
            falhas.append({"ticker": item["ticker"], "erro": type(exc).__name__})
    return {
        "tipo": tipo, "encontrados": len(candidatos), "adicionados": novos,
        "falhas": falhas, "ordem_persistencia": "NEON_ANTES_PLANILHA",
        "espelho_lista": espelho_lista,
        "cadastro_neon": "OK",
        "ignorados_qualidade": ignorados_qualidade,
    }


"""Reconciliação planilha × ``ativos``: órfãos entram na fila do garimpo.

Quem já está em ``ativos`` (ACAO/FII) já foi aprovado por algum caminho
de entrada (Radar, Oportunidades, catálogo CVM). A planilha
(BD_Acoes/BD_FIIs) não deve re-julgar esse ativo com o filtro de valor
(``eh_oportunidade_*``): sem reconciliação, um aprovado pelo Radar que
não passa no filtro de fundamentos nunca ganha linha na planilha — foi
assim que 20 ações + RZTR11 ficaram fora em 16/12/2026, mesmo com
snapshot EOD, fundamentos e proventos no Neon.

Este módulo é leitura pura. Ele lista os órfãos (em ``ativos``, ausentes
da aba) que têm fechamento > 0 em ``mercado_cotacoes_eod`` na data de
referência mais recente da tabela — a mesma fonte que
``modules.eod_snapshots._completar_orfaos`` usa para o snapshot mínimo.
Órfão sem cotação recente (ex.: BSLI3/BSLI4, suspensos) NÃO entra e é
listado em ``sem_cotacao``: sem lista hardcoded e sem inventar preço.
Se voltar a negociar, entra sozinho na rodada seguinte.

Quem escreve é o garimpo (``modules.scraper_acoes`` /
``modules.scraper_fiis``), na mesma fila de novatas, com prioridade
sobre a descoberta e dentro do teto existente por rodada. Reconciliada
não passa por ``_registrar_novatas_no_universo`` /
``_registrar_novatos_fiis_no_universo``: já está em ``ativos``, então
não conta no teto diário Radar+Oportunidades nem redispara coleta de
fundamentos/informes.

Nunca levanta exceção: Neon fora do ar devolve listas vazias e o
garimpo segue como hoje (best-effort, mesmo padrão dos módulos atuais).
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from modules.identidade_fiis import ticker_vigente_fii

logger = logging.getLogger(__name__)

CLASSES = ("ACAO", "FII")


def _resultado_vazio(erro=None):
    return {"orfaos": [], "sem_cotacao": [], "cnpjs": {},
            "data_referencia": None, "erro": erro}


def orfaos_da_planilha(sessao, classe, tickers_planilha):
    """Órfãos da classe ausentes da aba, separados por cotação recente.

    Devolve ``{"orfaos": [...], "sem_cotacao": [...], "cnpjs": {...},
    "data_referencia": <data|None>, "erro": <str|None>}``. ``orfaos``
    são os reconciliáveis (fechamento > 0 na data de referência mais
    recente de ``mercado_cotacoes_eod``), ordenados por ticker —
    determinístico, sem rodízio: reconciliação é dívida, não garimpo.
    ``sem_cotacao`` são os órfãos sem esse fechamento (suspensos ou
    ainda sem pregão importado), também ordenados. ``cnpjs`` traz o
    CNPJ já gravado em ``ativos`` de cada órfão que o tem (bruto, sem
    validar): é a matéria do fallback de identidade do garimpo quando
    o vínculo FCA por ticker falha (CSNA3/RAIZ55 em 16/12/2026) — a
    validação e o nome oficial ficam com quem resolve identidade.
    Nunca levanta
    exceção: em falha devolve listas vazias com o tipo do erro.
    """
    classe = str(classe or "").strip().upper()
    if classe not in CLASSES:
        return _resultado_vazio(erro=f"classe_desconhecida:{classe or '-'}")
    presentes = {
        str(t or "").strip().upper() for t in (tickers_planilha or [])
    }
    presentes.discard("")
    try:
        tickers = [
            str(linha[0]).strip().upper()
            for linha in sessao.execute(
                text("SELECT ticker FROM ativos WHERE tipo=:classe"
                     " ORDER BY ticker"),
                {"classe": classe},
            ).all()
            if linha and str(linha[0] or "").strip()
        ]
        orfaos_todos = [t for t in tickers if t not in presentes
                        and (classe != "FII" or ticker_vigente_fii(t) == t)]
        if not orfaos_todos:
            return _resultado_vazio()
        # CNPJ gravado em `ativos`, para o fallback de identidade.
        # Consulta separada e tolerante: sem a coluna (banco de teste
        # antigo) ou com falha, `cnpjs` fica vazio e o garimpo segue
        # só com o vínculo FCA por ticker, como antes.
        cnpjs = {}
        try:
            for ticker, cnpj in sessao.execute(
                text("SELECT ticker, cnpj FROM ativos WHERE tipo=:classe"),
                {"classe": classe},
            ).all():
                ticker = str(ticker or "").strip().upper()
                if ticker in orfaos_todos and str(cnpj or "").strip():
                    cnpjs[ticker] = str(cnpj).strip()
        except Exception:
            try:
                sessao.rollback()
            except Exception:
                pass
            cnpjs = {}
        data_ref = sessao.execute(
            text("SELECT MAX(data_referencia) FROM mercado_cotacoes_eod")
        ).scalar()
        if data_ref is None:
            # Sem nenhum pregão importado não há cotação que autorize a
            # linha: todos ficam declarados sem_cotacao, nenhum entra.
            return {"orfaos": [], "sem_cotacao": orfaos_todos,
                    "cnpjs": cnpjs, "data_referencia": None, "erro": None}
        com_cotacao = set()
        for ticker, fechamento in sessao.execute(
            text("SELECT ticker, fechamento FROM mercado_cotacoes_eod"
                 " WHERE data_referencia=:dia"),
            {"dia": data_ref},
        ).all():
            try:
                preco = float(fechamento)
            except (TypeError, ValueError):
                continue
            if preco > 0:
                com_cotacao.add(str(ticker or "").strip().upper())
        return {
            "orfaos": [t for t in orfaos_todos if t in com_cotacao],
            "sem_cotacao": [t for t in orfaos_todos if t not in com_cotacao],
            "cnpjs": cnpjs,
            "data_referencia": data_ref,
            "erro": None,
        }
    except Exception as exc:
        try:
            sessao.rollback()
        except Exception:
            pass
        logger.warning(
            "reconciliação %s indisponível (%s); garimpo segue sem ela.",
            classe, type(exc).__name__)
        return _resultado_vazio(erro=type(exc).__name__)


def buscar_orfaos(classe, tickers_planilha, session_factory=None):
    """Abre sessão e lista os órfãos; nunca levanta exceção.

    É o ponto que os scrapers chamam. Sem ``DATABASE_URL`` ou com o
    Neon fora, devolve listas vazias com ``erro`` preenchido — a
    rodada continua só com descoberta/populares, como hoje.
    """
    try:
        if session_factory is None:
            from atualizador_documentos import SessionDB
            session_factory = SessionDB
        with session_factory() as sessao:
            return orfaos_da_planilha(sessao, classe, tickers_planilha)
    except Exception as exc:
        logger.warning(
            "reconciliação %s não consultou o Neon (%s); segue sem ela.",
            classe, type(exc).__name__)
        return _resultado_vazio(erro=type(exc).__name__)

"""Fila independente, persistente e limitada de fundamentos de ações."""
from __future__ import annotations

import json
import re
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256

import requests
from sqlalchemy import text

from services.fundamentos_valuation import coletar_fundamentos_valuation

DDL = """
CREATE TABLE IF NOT EXISTS fila_fundamentos_acoes (
    ticker VARCHAR(20) PRIMARY KEY,
    ultima_tentativa TIMESTAMPTZ,
    ultimo_sucesso TIMESTAMPTZ,
    proxima_tentativa TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    estado VARCHAR(30) NOT NULL DEFAULT 'PENDENTE',
    tentativas INTEGER NOT NULL DEFAULT 0,
    detalhe JSONB NOT NULL DEFAULT '{}'
)
"""

logger = logging.getLogger(__name__)


def resumo_erro(exc, limite=240):
    """Registra a causa operacional sem persistir credenciais por acidente."""
    mensagem = " ".join(str(exc or "").split())
    mensagem = re.sub(
        r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+",
        r"\1[redigido]",
        mensagem,
    )
    mensagem = re.sub(
        r"(?i)\b(api[_-]?key|token|password|secret|client_secret)\b"
        r"(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redigido]",
        mensagem,
    )
    mensagem = re.sub(r"([?&])[^\s#]+", r"\1[parâmetros redigidos]", mensagem)
    return mensagem[:limite] or "sem mensagem fornecida"

def selecionar_pendentes(universo, estados, agora, limite,
                         somente_novos_e_falhas=False):
    """Não deixa um ativo com erro impedir a entrada dos demais.

    Com ``somente_novos_e_falhas`` (rodada de segurança diária e disparo
    na entrada de ação nova), só entram inéditos e falhas vencidas: quem
    já coletou — mesmo vencido — espera a rodada trimestral completa.
    """
    candidatos = []
    for ticker in sorted(set(universo)):
        estado = estados.get(ticker, {})
        proxima = estado.get("proxima_tentativa")
        if proxima and proxima > agora:
            continue
        tentativa = estado.get("ultima_tentativa")
        # Itens que deram erro devem voltar antes dos itens inéditos: quando a
        # sincronização oficial encontra o CNPJ que faltava, eles são a forma
        # mais rápida de confirmar que a correção realmente funcionou.
        prioridade = 0 if tentativa is None else 1 if estado.get("estado") == "FALHA" else 2
        if somente_novos_e_falhas and prioridade == 2:
            continue
        candidatos.append((prioridade, tentativa or agora, ticker))
    return [item[2] for item in sorted(candidatos)[:limite]]


def universo_fila(sessao, tickers_planilha):
    """Universo da coleta: união planilha ∪ ações em ``ativos``.

    A planilha sozinha deixava de fora quem entrou só pelo banco (Radar
    auto-add, catálogo CVM); ``ativos`` sozinho deixaria de fora quem foi
    incluído manualmente na planilha e ainda não sincronizou. A união é
    o conjunto seguro. FIIs ficam fora: fundamentos de FII têm coleta
    própria (informes mensais).
    """
    do_banco = sessao.execute(text(
        "SELECT ticker FROM ativos WHERE tipo='ACAO'")).scalars().all()
    return {str(t).strip().upper() for t in do_banco if t} | set(tickers_planilha)


def enfileirar_fundamentos(sessao, tickers):
    """Registra ações novas na fila, sem duplicar nem repriorizar sucesso.

    Chamado nos pontos de entrada de uma ação (Radar, sincronização da
    planilha, catálogo). Só cria linha para quem ainda não está na fila;
    quem já está — PENDENTE, EM_COLETA ou OK — não é tocado, então chamar
    de novo para o mesmo ticker é inofensivo (idempotência). Não faz
    commit: a transação é do chamador. Devolve os tickers efetivamente
    enfileirados agora. Nunca levanta exceção: falhar aqui não pode
    impedir a entrada do ativo — a rodada diária de segurança recolhe
    qualquer inédito que escapar.
    """
    candidatos = sorted({str(t or "").strip().upper() for t in tickers or []} - {""})
    if not candidatos:
        return []
    try:
        # Savepoint: uma falha aqui não pode abortar a transação do
        # chamador (que acabou de inserir o ativo).
        from contextlib import nullcontext

        savepoint = (sessao.begin_nested()
                     if hasattr(sessao, "begin_nested") else nullcontext())
        with savepoint:
            sessao.execute(text(DDL))
            enfileirados = []
            for ticker in candidatos:
                resultado = sessao.execute(text("""
                    INSERT INTO fila_fundamentos_acoes(ticker, estado)
                    VALUES (:ticker, 'PENDENTE')
                    ON CONFLICT(ticker) DO NOTHING
                    RETURNING ticker
                """), {"ticker": ticker})
                if resultado.scalar():
                    enfileirados.append(ticker)
        return enfileirados
    except Exception:
        logger.warning("enfileirar_fundamentos falhou para %s",
                       ", ".join(candidatos), exc_info=True)
        return []


def resumo_progresso(universo, estados):
    """Resumo estável para Telegram; não confunde o lote com o universo."""
    universo = set(universo)
    contagens = {"OK": 0, "PARCIAL": 0, "FALHA": 0, "EM_COLETA": 0}
    for ticker in universo:
        estado = str((estados.get(ticker) or {}).get("estado") or "PENDENTE")
        if estado in contagens:
            contagens[estado] += 1
    concluidos = contagens["OK"] + contagens["PARCIAL"]
    return {
        "total": len(universo),
        "concluidos": concluidos,
        "ok": contagens["OK"],
        "parciais": contagens["PARCIAL"],
        "falhas": contagens["FALHA"],
        "em_coleta": contagens["EM_COLETA"],
        "pendentes": max(0, len(universo) - sum(contagens.values())),
    }

class CacheCVM:
    """Reutiliza cada ZIP oficial no lote, sem guardar tudo em RAM."""
    def __init__(self, pasta):
        self.pasta = Path(pasta)

    def __call__(self, url, timeout=90):
        arquivo = self.pasta / sha256(url.encode()).hexdigest()
        if arquivo.exists():
            resposta = requests.Response()
            resposta.status_code = 200
            resposta._content = arquivo.read_bytes()
            return resposta
        resposta = requests.get(url, timeout=timeout)
        if resposta.status_code == 200:
            arquivo.write_bytes(resposta.content)
        return resposta

def executar_fila(limite=10, prazo_segundos=900, session_factory=None, planilha=None,
                  coletar=coletar_fundamentos_valuation,
                  somente_novos_e_falhas=False):
    if session_factory is None:
        from atualizador_documentos import SessionDB
        session_factory = SessionDB
    if planilha is None:
        from services.planilha_fundamentos_valuation import _planilha_padrao
        planilha = _planilha_padrao()
    limite = max(1, min(10, int(limite)))
    inicio = time.monotonic()
    from services.universo_acoes import ler_planilha, sincronizar_universo
    tickers_planilha = ler_planilha(planilha)
    with session_factory() as sessao:
        sessao.execute(text(DDL))
        sincronizar_universo(sessao, tickers_planilha)
        # Universo = planilha ∪ ações em ativos: quem entrou só pelo
        # banco (Radar, catálogo) também ganha fundamentos. O espelho
        # para a planilha grava em abas próprias por chave, então ticker
        # fora da BD_Acoes não quebra o espelho.
        universo = universo_fila(sessao, tickers_planilha)
        sessao.commit()
        estados = {r["ticker"]: dict(r) for r in sessao.execute(text(
            "SELECT * FROM fila_fundamentos_acoes")).mappings()}
    agora = datetime.now(timezone.utc)
    lote = selecionar_pendentes(universo, estados, agora, limite,
                                somente_novos_e_falhas=somente_novos_e_falhas)
    resultado = {"universo": len(universo), "selecionados": lote, "processados": [], "falhas": []}
    espelho_fundamentos, espelho_indicadores = [], []
    espelho_coberturas, espelho_proventos, espelho_eventos = [], [], []
    with TemporaryDirectory(prefix="fundamentos-cvm-") as pasta:
        cache = CacheCVM(pasta)
        from services.identidade_fundamentos_acoes import IdentidadeFCA
        identidade = IdentidadeFCA(http_get=cache)
        for ticker in lote:
            if time.monotonic() - inicio > prazo_segundos:
                break
            # Registrar antes da coleta também protege contra cancelamentos.
            momento = datetime.now(timezone.utc)
            with session_factory() as sessao:
                sessao.execute(text("""
                    INSERT INTO fila_fundamentos_acoes(ticker,ultima_tentativa,proxima_tentativa,estado,tentativas)
                    VALUES (:ticker,:agora,:proxima,'EM_COLETA',1)
                    ON CONFLICT(ticker) DO UPDATE SET ultima_tentativa=:agora,
                      proxima_tentativa=:proxima,estado='EM_COLETA',
                      tentativas=fila_fundamentos_acoes.tentativas+1
                """), {"ticker": ticker, "agora": momento,
                       "proxima": momento + timedelta(days=1)})
                sessao.commit()
            try:
                retorno = coletar(
                    ticker, anos=5, planilha=planilha,
                    session_factory=session_factory, http_get=cache,
                    identidade_resolver=identidade, espelhar_planilha=False,
                )
                espelho = retorno.pop("espelho_lote", None) or {}
                espelho_fundamentos.extend(espelho.get("fundamentos") or [])
                espelho_indicadores.extend(espelho.get("indicadores") or [])
                espelho_coberturas.extend(espelho.get("coberturas") or [])
                espelho_proventos.extend(espelho.get("proventos") or [])
                espelho_eventos.extend(espelho.get("eventos") or [])
                ok = retorno.get("status") == "ok"
                parcial = bool(retorno.get("falhas")) or retorno.get("metodos_prontos", 0) < retorno.get("metodos_total", 10)
                estado = "PARCIAL" if ok and parcial else "OK" if ok else "FALHA"
                detalhe = retorno
            except Exception as exc:
                ok = False
                estado = "FALHA"
                motivo = resumo_erro(exc)
                logger.warning(
                    "Coleta de fundamentos falhou para %s (%s): %s",
                    ticker,
                    type(exc).__name__,
                    motivo,
                )
                detalhe = {"erro": type(exc).__name__, "motivo": motivo}
            # Falhas entram automaticamente em novo lote no mesmo dia; assim
            # uma indisponibilidade de fonte não deixa a ação parada até a
            # próxima semana. Sucesso parcial é revisitado em dois dias.
            dias = 7 if ok and not parcial else 2 if ok else 0.25
            if ok and detalhe.get("falhas"):
                dias = 2
            momento = datetime.now(timezone.utc)
            with session_factory() as sessao:
                sessao.execute(text("""
                    UPDATE fila_fundamentos_acoes SET estado=:estado,
                      ultimo_sucesso=CASE WHEN :ok THEN :agora ELSE ultimo_sucesso END,
                      proxima_tentativa=:proxima,
                      detalhe=CAST(:detalhe AS JSONB) WHERE ticker=:ticker
                """), {"ticker": ticker, "estado": estado, "ok": ok,
                       "agora": momento,
                       "proxima": momento + timedelta(days=dias),
                       "detalhe": json.dumps(detalhe, default=str, ensure_ascii=False)})
                sessao.commit()
            resumo = {"ticker": ticker, "estado": estado, "detalhe": detalhe}
            resultado["processados"].append(resumo)
            estados[ticker] = {
                "estado": estado,
                "proxima_tentativa": agora + timedelta(days=dias),
            }
            if not ok or detalhe.get("falhas"):
                resultado["falhas"].append(ticker)
            time.sleep(2)
    # Um espelho por lote reduz dezenas de leituras/gravações para no máximo
    # quatro. Neon já foi confirmado acima, então uma falha aqui permanece
    # recuperável na próxima rodada sem perder fundamentos.
    if espelho_fundamentos or espelho_indicadores or espelho_proventos or espelho_eventos:
        try:
            from services.planilha_fundamentos_valuation import gravar_fundamentos_planilha
            from services.planilha_eventos_mercado import gravar_eventos_planilha
            gravar_fundamentos_planilha(espelho_fundamentos, espelho_indicadores, espelho_coberturas, planilha=planilha)
            gravar_eventos_planilha(espelho_proventos, espelho_eventos, planilha=planilha)
            resultado["espelho_planilha"] = "OK"
        except Exception as exc:
            resultado["espelho_planilha"] = "PENDENTE"
            resultado["erro_espelho_planilha"] = type(exc).__name__
            for item in resultado["processados"]:
                item["detalhe"]["planilha"] = {"estado": "PENDENTE", "erro": type(exc).__name__}
                if item["estado"] == "OK":
                    item["estado"] = "PARCIAL"
            logger.warning("Espelho consolidado do Sheets pendente: %s", type(exc).__name__)
    resultado["progresso"] = resumo_progresso(universo, estados)
    resultado["sucessos"] = sum(
        1 for item in resultado["processados"] if item["estado"] in {"OK", "PARCIAL"}
    )
    return resultado

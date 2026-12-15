"""API protegida da Central de Controle hospedada no GitHub Pages.

O site e' apenas a interface. Credenciais de Drive, GitHub, Neon e Telegram
permanecem somente no Render; o navegador envia um token administrativo de
sessao para solicitar operacoes ja existentes no robô.
"""

from __future__ import annotations

import hmac
import os
import re
import threading
import time
import uuid
import logging
from urllib.parse import urlencode
from datetime import datetime
from functools import wraps

from flask import Blueprint, jsonify, request

admin_api = Blueprint("admin_api", __name__)
logger = logging.getLogger(__name__)
# ETFs e BDRs podem ter dígitos no prefixo (ex.: A1MD34). A validação aceita
# somente símbolos curtos de bolsa, sem abrir espaço para URLs ou comandos.
_TICKER = re.compile(r"^[A-Z0-9]{4,10}$")
_TASKS: dict[str, dict] = {}
_STORAGE: dict[str, object] = {"status": "not_measured"}
_DRIVE_SCAN: dict[str, object] = {}
_EXTERNAL_HEALTH: dict[str, object] = {"drive": "checking", "github": "checking"}
_EXTERNAL_HEALTH_AT: datetime | None = None
_EXTERNAL_HEALTH_RUNNING = False


def _origens_permitidas() -> set[str]:
    bruto = os.environ.get("ADMIN_DASHBOARD_ORIGINS", "")
    return {item.strip().rstrip("/") for item in bruto.split(",") if item.strip()}


def _cors(resposta):
    origem = (request.headers.get("Origin") or "").rstrip("/")
    if origem and origem in _origens_permitidas():
        resposta.headers["Access-Control-Allow-Origin"] = origem
        resposta.headers["Vary"] = "Origin"
        resposta.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resposta.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resposta


@admin_api.after_request
def aplicar_cors(resposta):
    return _cors(resposta)


@admin_api.before_request
def responder_preflight():
    if request.method == "OPTIONS":
        return _cors(jsonify({"ok": True}))
    return None


def _token_configurado():
    return (os.environ.get("ADMIN_DASHBOARD_TOKEN") or "").strip()


# Freio de força bruta do token único (auditoria 15/12/2026): no máximo
# 20 falhas em 10 minutos por IP; acima disso, 429 até a janela passar.
# Em memória basta: o Render roda uma instância e o objetivo é só tornar
# chute de token inviável, não um limitador perfeito. Token correto nunca
# é freado e limpa o contador do IP.
_FALHAS_TOKEN: dict[str, list[float]] = {}
_FALHAS_LIMITE = 20
_FALHAS_JANELA_SEGUNDOS = 600
_FALHAS_LOCK = threading.Lock()


def _ip_cliente() -> str:
    encaminhado = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return encaminhado or request.remote_addr or "desconhecido"


def _falhas_recentes(ip: str, agora: float) -> list[float]:
    recentes = [t for t in _FALHAS_TOKEN.get(ip, [])
                if agora - t < _FALHAS_JANELA_SEGUNDOS]
    if recentes:
        _FALHAS_TOKEN[ip] = recentes
    else:
        _FALHAS_TOKEN.pop(ip, None)
    return recentes


def exige_admin(funcao):
    @wraps(funcao)
    def protegida(*args, **kwargs):
        esperado = _token_configurado()
        recebido = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if not esperado:
            return jsonify({"message": "ADMIN_DASHBOARD_TOKEN não está configurado no Render."}), 503
        ip = _ip_cliente()
        agora = time.monotonic()
        with _FALHAS_LOCK:
            freado = len(_falhas_recentes(ip, agora)) >= _FALHAS_LIMITE
        if freado and not hmac.compare_digest(recebido, esperado):
            return jsonify({"message": "Muitas tentativas. Aguarde alguns minutos."}), 429
        if not recebido or not hmac.compare_digest(recebido, esperado):
            with _FALHAS_LOCK:
                _FALHAS_TOKEN.setdefault(ip, []).append(agora)
            return jsonify({"message": "Acesso administrativo não autorizado."}), 401
        with _FALHAS_LOCK:
            _FALHAS_TOKEN.pop(ip, None)
        return funcao(*args, **kwargs)
    return protegida


def _registrar_tarefa(action: str, descricao: str, alvo=None):
    tarefa_id = str(uuid.uuid4())[:8]
    from services.historico_operacional import iniciar_evento
    evento_id = iniciar_evento(
        action, origem="PAINEL_ADMIN", ticker=alvo, mensagem=descricao,
        detalhes={"task_id": tarefa_id},
    )
    _TASKS[tarefa_id] = {
        "id": tarefa_id,
        "action": action,
        "label": descricao,
        "target": alvo,
        "status": "em_andamento",
        "when": datetime.now().strftime("%d/%m %H:%M"),
        "event_id": evento_id,
        "progress": [{"at": datetime.now().isoformat(), "message": "Tarefa recebida pelo painel."}],
    }
    return tarefa_id


def _executar_em_background(tarefa_id: str, funcao, *args):
    def executar():
        from services.historico_operacional import concluir_evento, registrar_progresso, registrar_resultado
        try:
            _TASKS[tarefa_id]["progress"].append({"at": datetime.now().isoformat(), "message": "Execução iniciada no robô."})
            registrar_progresso(_TASKS[tarefa_id].get("event_id"), "Execução iniciada no robô.")
            retorno = funcao(*args)
            detalhes = getattr(retorno, "detalhes_painel", None)
            if callable(detalhes):
                registrar_resultado(_TASKS[tarefa_id].get("event_id"), detalhes())
            mensagem = _resumo_retorno(retorno) or _TASKS[tarefa_id]["label"]
            status_retorno = str((retorno.get("status") if isinstance(retorno, dict)
                                  else getattr(retorno, "status", "")) or "").lower()
            erro_retorno = (retorno.get("erro") if isinstance(retorno, dict)
                            else getattr(retorno, "erro", None))
            falhou = status_retorno in {"erro", "falha", "failed"} or bool(erro_retorno)
            _TASKS[tarefa_id]["status"] = "falha" if falhou else "ok"
            if falhou:
                _TASKS[tarefa_id]["error"] = str(erro_retorno or status_retorno)[:1000]
            _TASKS[tarefa_id]["progress"].append({"at": datetime.now().isoformat(), "message": mensagem})
            registrar_progresso(_TASKS[tarefa_id].get("event_id"), mensagem)
            concluir_evento(_TASKS[tarefa_id].get("event_id"), sucesso=not falhou,
                            mensagem=mensagem, erro=str(erro_retorno or status_retorno) if falhou else None)
        except Exception as exc:  # detalhes ficam somente no log privado Render
            _TASKS[tarefa_id]["status"] = "falha"
            _TASKS[tarefa_id]["error"] = type(exc).__name__
            _TASKS[tarefa_id]["progress"].append({"at": datetime.now().isoformat(), "message": f"Falha: {type(exc).__name__}"})
            registrar_progresso(_TASKS[tarefa_id].get("event_id"), f"Falha: {type(exc).__name__}")
            concluir_evento(_TASKS[tarefa_id].get("event_id"), sucesso=False,
                            erro=type(exc).__name__)
    threading.Thread(target=executar, daemon=True).start()


def _resumo_retorno(retorno) -> str:
    if retorno is None:
        return "Concluída sem resumo retornado."
    mensagem = getattr(retorno, "mensagem_telegram", None)
    if callable(mensagem):
        try:
            return str(mensagem())[:1500]
        except Exception:
            pass
    if isinstance(retorno, dict):
        pares = [f"{chave}: {valor}" for chave, valor in retorno.items() if isinstance(valor, (str, int, float, bool))]
        return "; ".join(pares)[:1500] or "Concluída."
    return str(retorno)[:1500]


def _medir_armazenamento():
    """Medição leve do Neon e do diretório raiz usado pelo robô no Drive."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB

    _STORAGE.update({"status": "measuring", "phase": "Medindo banco Neon…", "error": None,
                     "started_at": datetime.now().strftime("%d/%m/%Y %H:%M")})
    try:
        session = SessionDB()
        try:
            banco_bytes = int(session.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
            tabelas_bytes = int(session.execute(text(
                "SELECT COALESCE(SUM(pg_total_relation_size(relid)), 0) "
                "FROM pg_catalog.pg_statio_user_tables"
            )).scalar() or 0)
        finally:
            session.close()
        _STORAGE.update({"phase": "Neon medido. Contando arquivos da pasta do robô no Drive…",
                         "neon": {"database_bytes": banco_bytes, "tables_bytes": tabelas_bytes}})
        from modules.GoogleDriveManager import GoogleDriveManager
        drive = GoogleDriveManager().medir_armazenamento_robo(
            tempo_maximo_segundos=90, estado=_DRIVE_SCAN
        )
        _STORAGE.update({
            "status": "ready" if drive.get("medicao_concluida", True) else "partial",
            "phase": ("Medição concluída." if drive.get("medicao_concluida", True)
                      else "Medição parcial: toque em Medir agora para continuar das pastas restantes. Os valores exibidos são parciais."),
            "measured_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "neon": {"database_bytes": banco_bytes, "tables_bytes": tabelas_bytes},
            "drive": drive,
        })
    except Exception as exc:
        _STORAGE.update({"status": "error", "phase": "Falha na medição.", "error": type(exc).__name__})


def _verificar_servicos_externos():
    """Testa Drive e GitHub com as credenciais já guardadas no Render."""
    global _EXTERNAL_HEALTH_AT, _EXTERNAL_HEALTH_RUNNING
    resultado = {"drive": "error", "github": "error"}
    try:
        from modules.GoogleDriveManager import GoogleDriveManager
        GoogleDriveManager().service.about().get(fields="storageQuota(usage)").execute()
        resultado["drive"] = "ok"
    except Exception:
        resultado["drive"] = "error"

    try:
        import requests
        token = (os.environ.get("GITHUB_ACTIONS_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
        repo = (os.environ.get("GITHUB_REPOSITORY") or "WandesonMarcone/robo-financeiro").strip()
        if not token:
            resultado["github"] = "missing"
        else:
            resposta = requests.get(
                f"https://api.github.com/repos/{repo}/actions/runs?per_page=1",
                headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
                timeout=12,
            )
            resultado["github"] = "ok" if resposta.status_code == 200 else "error"
    except Exception:
        resultado["github"] = "error"
    _EXTERNAL_HEALTH.update(resultado)
    _EXTERNAL_HEALTH_AT = datetime.now()
    _EXTERNAL_HEALTH_RUNNING = False


def _saude_externa_atual() -> dict:
    """Evita chamadas externas em toda atualização da tela; renova a cada 5 min."""
    global _EXTERNAL_HEALTH_AT, _EXTERNAL_HEALTH_RUNNING
    vencida = _EXTERNAL_HEALTH_AT is None or (datetime.now() - _EXTERNAL_HEALTH_AT).total_seconds() > 300
    if vencida and not _EXTERNAL_HEALTH_RUNNING:
        _EXTERNAL_HEALTH.update({"drive": "checking", "github": "checking"})
        _EXTERNAL_HEALTH_RUNNING = True
        threading.Thread(target=_verificar_servicos_externos, daemon=True).start()
    return dict(_EXTERNAL_HEALTH)


@admin_api.route("/api/admin/storage", methods=["GET"])
@exige_admin
def armazenamento():
    """Retorna a última medição e dispara uma nova sem bloquear a interface."""
    atualizar = str(request.args.get("refresh") or "").lower() in {"1", "true", "sim"}
    if atualizar or _STORAGE.get("status") == "not_measured":
        if _STORAGE.get("status") != "measuring":
            threading.Thread(target=_medir_armazenamento, daemon=True).start()
    return jsonify(_STORAGE)


def _coletar_documentos_isolados(ticker: str, periodo: str | None):
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import Ativo
    from sqlalchemy import func

    session = SessionDB()
    try:
        ativo = session.query(Ativo).filter(func.upper(Ativo.ticker) == ticker).first()
        if ativo is None:
            raise ValueError("ATIVO_NAO_CADASTRADO")
        tipo = str(getattr(ativo.tipo, "value", ativo.tipo) or "").upper()
    finally:
        session.close()
    if tipo == "FII":
        from pipeline_dados.coletor_fnet import ColetorFnet
        return ColetorFnet().coletar(dias=int(periodo or 30), ticker=ticker)
    else:
        from pipeline_dados.coletor_docs_acoes import RelatoriosAcoesCVM
        return RelatoriosAcoesCVM().vasculhar_documentos(ticker=ticker)


def _indicadores_planilha_para_painel(ticker: str, tipo: str) -> dict:
    """Lê os indicadores que o workflow isolado realmente atualiza.

    A atualização cíclica escreve primeiro na planilha. Ela não deve ser
    apresentada como se tivesse persistido cotação e DY nas tabelas contábeis
    do Neon. O cache de cinco minutos evita uma chamada ao Sheets por clique.
    """
    try:
        from services.planilhas import buscar_ativo_na_planilha
        item = buscar_ativo_na_planilha(ticker, tipo == "FII")
    except Exception:
        item = None
    if not item:
        return {"source": "Planilha indisponível ou ativo sem indicadores", "fields": []}
    if tipo == "FII":
        campos = [
            ["Cotação", item.get("preco")], ["P/VP", item.get("pvp")],
            ["Dividend Yield", item.get("dy")], ["VPA", item.get("vpa")],
            ["Dividendo mensal", item.get("div_mensal")],
            ["Tipo", item.get("tipo")], ["Setor", item.get("setor")],
        ]
    else:
        campos = [
            ["Cotação", item.get("preco")], ["Dividend Yield", item.get("dy")],
            ["P/L", item.get("pl")], ["P/VP", item.get("pvp")],
            ["ROE", item.get("roe")], ["Setor", item.get("setor")],
            ["Subsetor", item.get("subsetor")],
        ]
    return {
        "source": "Planilha de investimentos — atualizada pelo GitHub Actions",
        "updated_at": item.get("atualizado_em") or None,
        "fields": [[nome, valor] for nome, valor in campos if valor not in (None, "", "N/A")],
    }


def _monitorar_atualizacao_isolada(evento_id: int | None, ticker: str, iniciado_ts: float,
                                   workflow="atualizacao-isolada.yml", max_tentativas=30,
                                   mensagem_sucesso=None) -> None:
    """Converte o aceite do dispatch no resultado real do workflow, quando visível."""
    import time
    import requests
    from services.historico_operacional import concluir_evento, registrar_progresso

    token = (os.environ.get("GITHUB_ACTIONS_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "WandesonMarcone/robo-financeiro").strip()
    if not token:
        registrar_progresso(evento_id, "Monitoramento indisponível: GITHUB_ACTIONS_TOKEN não configurado.")
        concluir_evento(evento_id, sucesso=False,
                        mensagem="Workflow enviado, mas o acompanhamento não foi configurado.",
                        erro="GITHUB_ACTIONS_TOKEN_MISSING")
        return
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=5"
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"}
    encontrado = None
    for tentativa in range(max_tentativas):
        time.sleep(12 if tentativa == 0 else 20)
        try:
            resposta = requests.get(url, headers=headers, timeout=12)
            if resposta.status_code != 200:
                continue
            execucoes = resposta.json().get("workflow_runs") or []
            candidatos = []
            for execucao in execucoes:
                try:
                    criado = datetime.fromisoformat(str(execucao.get("created_at") or "").replace("Z", "+00:00")).timestamp()
                except (TypeError, ValueError):
                    criado = 0
                # Não confunde uma execução isolada antiga com a que acabou
                # de ser disparada pelo painel.
                if criado >= iniciado_ts - 15:
                    candidatos.append(execucao)
            if candidatos:
                encontrado = candidatos[0]
                if tentativa == 0:
                    registrar_progresso(evento_id, f"Workflow localizado no GitHub Actions: {encontrado.get('html_url') or 'sem link'}")
                if encontrado.get("status") == "completed":
                    sucesso = encontrado.get("conclusion") == "success"
                    registrar_progresso(evento_id, "Workflow concluído com sucesso." if sucesso else f"Workflow terminou em {encontrado.get('conclusion') or 'falha'}.")
                    concluir_evento(evento_id, sucesso=sucesso,
                                   mensagem=((mensagem_sucesso or "Atualização isolada concluída no GitHub Actions. Reabra o ativo para consultar os indicadores atualizados.")
                                             if sucesso else "Atualização isolada terminou com falha no GitHub Actions."),
                                   erro=None if sucesso else str(encontrado.get("conclusion") or "GITHUB_ACTION_FAILED"))
                    return
        except Exception:
            continue
    registrar_progresso(evento_id, "O workflow não finalizou dentro da janela de acompanhamento.")
    concluir_evento(evento_id, sucesso=False,
                    mensagem="Workflow não finalizou dentro da janela de acompanhamento.",
                    erro="GITHUB_ACTION_TIMEOUT")


def _varrer_fnet_pelo_painel(dias: int):
    """Executa apenas FNET; não mistura CVM, ações ou a fila residual."""
    from pipeline_dados.coletor_fnet import ColetorFnet
    return ColetorFnet().coletar(dias=dias)


def _buscar_relatorio_gerencial_historico_fii(dias: int):
    """Backfill controlado: ignora a trava de dezembro somente nesta operação."""
    from pipeline_dados.coletor_fnet import ColetorFnet
    return ColetorFnet().coletar(dias=dias, permitir_backfill=True)


def _diagnostico_fontes():
    """Executa uma amostra curta; o diagnóstico completo continua no Actions."""
    from scripts.diagnostico_fontes import diagnosticar
    tickers = (os.environ.get("DIAGNOSTICO_TICKERS") or "PETR4,MXRF11,HGLG11").split(",")
    return diagnosticar(tickers, limite=min(3, len(tickers)), pausa=2, orcamento=120)


def _ativos_para_painel(limite: int = 300, busca: str | None = None,
                        tipo: str | None = None) -> tuple[list[dict], dict]:
    """Leitura curta do cadastro no Neon, sem acionar coletas externas."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos
    from sqlalchemy import case, func, text

    session = SessionDB()
    try:
        consulta = (
            session.query(
                Ativo.id, Ativo.ticker, Ativo.tipo,
                func.count(DocumentosQualitativos.id).label("documentos"),
                func.sum(case((DocumentosQualitativos.status_processamento.in_(("PENDENTE", "PENDENTE_ACAO")), 1), else_=0)).label("pendentes"),
                func.sum(case((DocumentosQualitativos.status_processamento == "AGUARDANDO_REVISAO", 1), else_=0)).label("revisao"),
                func.sum(case((DocumentosQualitativos.status_processamento == "SALVO_DRIVE", 1), else_=0)).label("salvos_drive"),
                func.max(DocumentosQualitativos.data_atualizacao).label("ultimo_documento_em"),
            )
            .outerjoin(DocumentosQualitativos, DocumentosQualitativos.ativo_id == Ativo.id)
        )
        if busca:
            consulta = consulta.filter(func.upper(Ativo.ticker).like(f"%{busca.upper()}%"))
        if tipo in {"ACAO", "FII"}:
            consulta = consulta.filter(Ativo.tipo == tipo)
        linhas = consulta.group_by(Ativo.id, Ativo.ticker, Ativo.tipo).order_by(Ativo.ticker.asc()).limit(min(max(limite, 1), 300)).all()
        ativos = [{
            "ticker": linha.ticker,
            "tipo": str(getattr(linha.tipo, "value", linha.tipo) or "—"),
            "documentos": int(linha.documentos or 0),
            "pendentes": int(linha.pendentes or 0),
            "revisao": int(linha.revisao or 0),
            "salvos_drive": int(linha.salvos_drive or 0),
            "ultimo_documento_em": linha.ultimo_documento_em.isoformat() if linha.ultimo_documento_em else None,
        } for linha in linhas]
        # Instrumentos cotados têm cadastro próprio e não possuem fluxo documental.
        # Ainda assim, são ativos acompanhados e precisam entrar em "Todos"
        # e no contador da Central, sem fingir que são ações ou FIIs.
        if tipo in (None, "", "ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"):
            internacionais = session.execute(text("""
                WITH ultima AS (
                    SELECT DISTINCT ON (instrumento_id) instrumento_id, referencia_em
                    FROM observacoes_instrumentos_internacionais
                    ORDER BY instrumento_id, referencia_em DESC
                )
                SELECT i.ticker, i.tipo, u.referencia_em
                FROM instrumentos_internacionais i
                LEFT JOIN ultima u ON u.instrumento_id=i.id
                WHERE i.ativo=TRUE AND (:tipo='' OR i.tipo=:tipo)
                ORDER BY i.ticker ASC
                LIMIT :limite
            """), {"tipo": tipo or "", "limite": min(max(limite, 1), 300)}).mappings().all()
            ativos.extend({
                "ticker": linha["ticker"], "tipo": linha["tipo"],
                "documentos": 0, "pendentes": 0, "revisao": 0, "salvos_drive": 0,
                "ultimo_documento_em": None,
                "ultima_cotacao_em": linha["referencia_em"].isoformat() if linha["referencia_em"] else None,
                "instrumento_internacional": True,
            } for linha in internacionais)
        ativos.sort(key=lambda item: item["ticker"])
        totais = {
            "assets": len(ativos),
            "acoes": sum(item["tipo"] == "ACAO" for item in ativos),
            "fiis": sum(item["tipo"] == "FII" for item in ativos),
            "etfs": sum(item["tipo"] == "ETF" for item in ativos),
            "bdrs": sum(item["tipo"] == "BDR" for item in ativos),
            "criptos": sum(item["tipo"] == "CRIPTO" for item in ativos),
            "moedas": sum(item["tipo"] == "MOEDA" for item in ativos),
            "documentos": sum(item["documentos"] for item in ativos),
            "pendentes": sum(item["pendentes"] for item in ativos),
        }
        return ativos, totais
    finally:
        session.close()


def _historico_para_painel(limite: int = 25) -> dict:
    """Lê somente a auditoria que já foi persistida no Neon."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import EventoOperacional, HistoricoNotificacao

    session = SessionDB()
    try:
        eventos = session.query(EventoOperacional).order_by(EventoOperacional.iniciado_em.desc()).limit(limite).all()
        notificacoes = session.query(HistoricoNotificacao).order_by(HistoricoNotificacao.criado_em.desc()).limit(limite).all()
        return {
            "operations": [{
                "id": e.id, "type": e.tipo, "origin": e.origem, "ticker": e.ticker,
                "status": e.status, "message": e.mensagem or "", "error": e.erro or "",
                "started_at": e.iniciado_em.isoformat() if e.iniciado_em else None,
                "finished_at": e.concluido_em.isoformat() if e.concluido_em else None,
                "details": _detalhes_evento(e.detalhes),
            } for e in eventos],
            "notifications": [{
                "id": n.id, "type": n.tipo, "ticker": n.ticker, "channel": n.canal,
                "status": n.status, "summary": n.resumo or "", "error": n.erro or "",
                "audience": getattr(n, "audiencia", "USUARIO") or "USUARIO",
                "user_id": getattr(n, "usuario_id", None),
                "created_at": n.criado_em.isoformat() if n.criado_em else None,
                "sent_at": n.enviado_em.isoformat() if n.enviado_em else None,
            } for n in notificacoes],
        }
    finally:
        session.close()


def _usuarios_para_painel(limite: int = 100) -> list[dict]:
    """Visão administrativa: usuários, favoritos, alertas e última entrega."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    session = SessionDB()
    try:
        linhas = session.execute(text("""
            SELECT u.id, u.nome, u.email, u.papel, u.status_cadastro, u.ativo,
                   COALESCE(p.alertas_ativos, TRUE) AS alertas_ativos,
                   p.variacao_minima_percentual,
                   COUNT(DISTINCT aa.ativo_id) + COUNT(DISTINCT fii.instrumento_id) AS favoritos,
                   MAX(h.enviado_em) AS ultima_notificacao
            FROM usuarios u
            LEFT JOIN preferencias_alertas_usuarios p ON p.usuario_id = u.id
            LEFT JOIN ativos_acompanhados aa ON aa.usuario_id = u.id
            LEFT JOIN favoritos_instrumentos_internacionais fii ON fii.usuario_id = u.id
            LEFT JOIN historico_notificacoes h ON h.usuario_id = u.id
            GROUP BY u.id, u.nome, u.email, u.papel, u.status_cadastro, u.ativo,
                     p.alertas_ativos, p.variacao_minima_percentual
            ORDER BY u.id ASC LIMIT :limite
        """), {"limite": min(max(int(limite), 1), 200)}).mappings().all()
        return [{"id": x["id"], "name": x["nome"] or "Sem nome", "email": x["email"] or "",
                 "role": x["papel"] or "USUARIO", "status": x["status_cadastro"] or "—",
                 "active": bool(x["ativo"]), "alerts_active": bool(x["alertas_ativos"]),
                 "threshold": float(x["variacao_minima_percentual"]) if x["variacao_minima_percentual"] is not None else None,
                 "favorites": int(x["favoritos"] or 0),
                 "last_notification": x["ultima_notificacao"].isoformat() if x["ultima_notificacao"] else None}
                for x in linhas]
    finally:
        session.close()


def _detalhes_evento(valor) -> dict:
    try:
        import json
        resultado = json.loads(valor or "{}")
        return resultado if isinstance(resultado, dict) else {}
    except (TypeError, ValueError):
        return {}


def _alertas_para_painel(limite: int = 80) -> list[dict]:
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import Ativo
    from pipeline_dados.modelos_alertas import AlertaEvento

    session = SessionDB()
    try:
        linhas = session.query(AlertaEvento, Ativo.ticker).join(
            Ativo, Ativo.id == AlertaEvento.ativo_id
        ).order_by(AlertaEvento.data_evento.desc()).limit(limite).all()
        return [{
            "ticker": ticker, "indicator": alerta.indicador, "type": alerta.tipo_alerta,
            "reason": alerta.motivo, "severity": alerta.severidade,
            "sent": bool(alerta.telegram_enviado),
            "at": alerta.data_evento.isoformat() if alerta.data_evento else None,
            "variation": float(alerta.variacao_percentual) if alerta.variacao_percentual is not None else None,
        } for alerta, ticker in linhas]
    finally:
        session.close()


def _fontes_para_painel() -> dict:
    """Estado conhecido: configurado não é tratado como teste bem-sucedido."""
    import config
    def configurada(nome: str) -> str:
        return "configured" if (os.environ.get(nome) or getattr(config, nome, None)) else "missing"
    return {
        "sources": [
            {"name": "Google Drive", "status": _saude_externa_atual().get("drive", "checking"), "detail": "Credenciais do Drive"},
            {"name": "GitHub Actions", "status": _saude_externa_atual().get("github", "checking"), "detail": "Token de consulta"},
            {"name": "FNET / B3", "status": "unknown", "detail": "Use Diagnosticar fontes para teste pontual"},
            {"name": "CVM", "status": "unknown", "detail": "Use Diagnosticar fontes para teste pontual"},
            {"name": "OpenAI", "status": configurada("OPENAI_API_KEY"), "detail": "Chave configurada"},
            {"name": "Groq", "status": configurada("GROQ_API_KEY"), "detail": "Chave configurada"},
            {"name": "OpenRouter", "status": configurada("OPENROUTER_API_KEY"), "detail": "Chave configurada"},
        ]
    }


def _detalhe_ativo_para_painel(ticker: str) -> dict | None:
    """Ficha administrativa de um ativo, sem requisitar dados de mercado."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import (
        Ativo, DadosFinanceirosAcoes, DadosFinanceirosFiis, DocumentosQualitativos,
        EventoOperacional,
    )
    from sqlalchemy import func, text

    session = SessionDB()
    try:
        ativo = session.query(Ativo).filter(func.upper(Ativo.ticker) == ticker).first()
        if not ativo:
            return None
        tipo = str(getattr(ativo.tipo, "value", ativo.tipo) or "")
        documentos = session.query(DocumentosQualitativos).filter_by(ativo_id=ativo.id).order_by(
            DocumentosQualitativos.data_publicacao.desc(), DocumentosQualitativos.id.desc()
        ).limit(12).all()
        ultima_operacao = session.query(EventoOperacional).filter(
            func.upper(EventoOperacional.ticker) == ticker
        ).order_by(EventoOperacional.iniciado_em.desc()).first()
        dados = {"data_referencia": None, "data_coleta": None, "campos": []}
        if tipo == "FII":
            linha = session.query(DadosFinanceirosFiis).filter_by(ativo_id=ativo.id).order_by(
                DadosFinanceirosFiis.data_referencia.desc()
            ).first()
            if linha:
                dados = {
                    "data_referencia": linha.data_referencia.isoformat() if linha.data_referencia else None,
                    "data_coleta": None,
                    "campos": [
                        ["Patrimônio líquido", linha.patrimonio_liquido], ["Cotistas", linha.cotistas],
                        ["Cotas emitidas", linha.cotas_emitidas], ["Vacância física", linha.vacancia_fisica],
                    ],
                }
        else:
            linha = session.query(DadosFinanceirosAcoes).filter_by(ativo_id=ativo.id).order_by(
                DadosFinanceirosAcoes.data_referencia.desc()
            ).first()
            if linha:
                dados = {
                    "data_referencia": linha.data_referencia.isoformat() if linha.data_referencia else None,
                    "data_coleta": linha.data_coleta.isoformat() if linha.data_coleta else None,
                    "campos": [
                        ["Patrimônio líquido", linha.patrimonio_liquido], ["Receita", linha.receita],
                        ["Lucro líquido", linha.lucro_liquido], ["Dívida líquida", linha.divida_liquida],
                    ],
                }
        indicadores_mercado = _indicadores_planilha_para_painel(ativo.ticker, tipo)
        if indicadores_mercado["fields"]:
            # Mantém os dados oficiais do Neon e acrescenta os indicadores de
            # mercado da planilha, sem fingir que são a mesma fonte.
            dados["campos"] = indicadores_mercado["fields"] + dados["campos"]
        dados["fonte_mercado"] = indicadores_mercado["source"]
        dados["mercado_atualizado_em"] = indicadores_mercado.get("updated_at")
        try:
            manuais = session.execute(text(
                "SELECT chave, valor_texto, fonte, data_referencia, bloqueado, atualizado_em "
                "FROM indicadores_manuais_ativos WHERE ativo_id = :ativo_id ORDER BY chave"
            ), {"ativo_id": ativo.id}).mappings().all()
            dados["indicadores_manuais"] = [{"key": x["chave"], "value": x["valor_texto"], "source": x["fonte"],
                "reference_date": x["data_referencia"].isoformat() if x["data_referencia"] else None,
                "locked": bool(x["bloqueado"]), "updated_at": x["atualizado_em"].isoformat() if x["atualizado_em"] else None} for x in manuais]
        except Exception:
            session.rollback()
            dados["indicadores_manuais"] = []
        # A sobreposição é uma decisão humana separada da coleta. Se a migração
        # ainda não tiver sido aplicada, a ficha continua disponível normalmente.
        classificacao_manual = None
        try:
            linha_manual = session.execute(text(
                "SELECT classe, segmento, estrategia, bloqueado, atualizado_em "
                "FROM sobreposicoes_manuais_ativos WHERE ativo_id = :ativo_id"
            ), {"ativo_id": ativo.id}).mappings().first()
            if linha_manual:
                classificacao_manual = {
                    "classe": linha_manual["classe"],
                    "segmento": linha_manual["segmento"],
                    "estrategia": linha_manual["estrategia"],
                    "bloqueado": bool(linha_manual["bloqueado"]),
                    "updated_at": linha_manual["atualizado_em"].isoformat() if linha_manual["atualizado_em"] else None,
                }
        except Exception:
            session.rollback()
        cobertura_valuation = []
        try:
            linhas_cobertura = session.execute(text("""
                SELECT metodo,status,anos_disponiveis,periodo_inicial,periodo_final,
                       campos_ausentes,observacao,atualizado_em
                FROM cobertura_valuation_ativos
                WHERE ticker=:ticker ORDER BY metodo
            """), {"ticker": ticker}).mappings().all()
            cobertura_valuation = [{
                "method": x["metodo"], "status": x["status"], "years": x["anos_disponiveis"],
                "first_period": x["periodo_inicial"].isoformat() if x["periodo_inicial"] else None,
                "last_period": x["periodo_final"].isoformat() if x["periodo_final"] else None,
                "missing": x["campos_ausentes"] or [], "note": x["observacao"],
                "updated_at": x["atualizado_em"].isoformat() if x["atualizado_em"] else None,
            } for x in linhas_cobertura]
        except Exception:
            session.rollback()
        return {
            "ticker": ativo.ticker, "tipo": tipo,
            "documents": [_serializar_documento(doc, ativo.ticker, tipo) for doc in documentos],
            "documents_total": session.query(func.count(DocumentosQualitativos.id)).filter_by(ativo_id=ativo.id).scalar() or 0,
            "pending_documents": session.query(func.count(DocumentosQualitativos.id)).filter(
                DocumentosQualitativos.ativo_id == ativo.id,
                DocumentosQualitativos.status_processamento == ("PENDENTE" if tipo == "FII" else "PENDENTE_ACAO"),
            ).scalar() or 0,
            "financial": dados,
            "valuation_coverage": cobertura_valuation,
            "manual_classification": classificacao_manual,
            "last_scan": {
                "type": ultima_operacao.tipo, "status": ultima_operacao.status,
                "at": ultima_operacao.iniciado_em.isoformat() if ultima_operacao and ultima_operacao.iniciado_em else None,
                "finished_at": ultima_operacao.concluido_em.isoformat() if ultima_operacao and ultima_operacao.concluido_em else None,
            } if ultima_operacao else None,
        }
    finally:
        session.close()


def _origem_documento(documento) -> tuple[str, str]:
    """Retorna uma origem auditável sem confundir a URL da fonte com o Drive."""
    url_drive = str(getattr(documento, "url_pdf", None) or "").strip()
    if "drive.google.com" in url_drive:
        return "Google Drive", url_drive
    if url_drive:
        return "Fonte oficial registrada", url_drive
    id_b3 = str(getattr(documento, "id_b3", None) or "").strip()
    if id_b3:
        # A B3 pode exigir cookies para servir o PDF. O painel identifica este
        # botão como origem, e não promete que seja um link público do arquivo.
        return "B3/FNET", "https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento?" + urlencode({"id": id_b3})
    return "Origem não registrada", ""



def _url_http_segura(valor) -> str:
    """Só http(s) vira link no painel — nada de esquema estranho."""
    url = str(valor or "").strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def _links_documento(documento) -> dict:
    """Links para o administrador analisar o documento antes de decidir.

    Origem oficial e Drive são coisas distintas: ``url_origem`` guarda o
    link da fonte (CVM/FNET) e ``url_pdf`` é sobrescrito com o link do
    Drive após o upload. Documento em revisão pode ainda não ter Drive —
    nesse caso ``drive_url`` vem vazio e o cartão mostra só a origem.
    Sem ``url_origem``, a rota oficial do FNET é montada do ``id_b3``
    (a B3 pode exigir sessão no navegador; é a rota registrada).
    """
    url_pdf = _url_http_segura(getattr(documento, "url_pdf", None))
    drive_url = url_pdf if "drive.google.com" in url_pdf else ""
    origem_url = _url_http_segura(getattr(documento, "url_origem", None))
    if not origem_url and url_pdf and not drive_url:
        origem_url = url_pdf
    id_b3 = str(getattr(documento, "id_b3", None) or "").strip()
    if not origem_url and id_b3:
        origem_url = ("https://fnet.bmfbovespa.com.br/fnet/publico/"
                      "downloadDocumento?" + urlencode({"id": id_b3}))
    if "fnet" in origem_url or "bmfbovespa" in origem_url:
        origem_rotulo = "Abrir origem B3/FNET"
    elif "cvm" in origem_url:
        origem_rotulo = "Abrir origem CVM"
    elif origem_url:
        origem_rotulo = "Abrir documento na fonte"
    else:
        origem_rotulo = ""
    return {
        "origem_url": origem_url,
        "origem_rotulo": origem_rotulo,
        "drive_url": drive_url,
    }


def _assunto_exibicao(assunto) -> str:
    """Assunto em texto humano, sem código interno cru no cartão.

    O coletor grava metadados como ``2026-10-31
    BACKFILL_GERENCIAL_ENTREGA:2026-12-04`` no assunto. Para exibição,
    datas ISO soltas e tokens em caixa alta com sublinhado/dois-pontos
    saem; o texto humano que houver permanece. Nada é inventado: se só
    havia código, o resultado é vazio e o cartão omite a linha.
    """
    import re

    texto = str(assunto or "").strip()
    if not texto:
        return ""
    partes = []
    for trecho in texto.split(";"):
        trecho = trecho.strip()
        # Remove tokens de código interno e datas ISO repetidas.
        trecho = re.sub(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?::[^\s;]+)?\b",
                        "", trecho)
        trecho = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "", trecho)
        trecho = re.sub(r"\s+", " ", trecho).strip(" ·-—,")
        if trecho:
            partes.append(trecho)
    return "; ".join(partes)


def _leituras_ia_documento(documento) -> dict | None:
    """As duas leituras da dupla checagem, quando persistidas em resumo_ia.

    Só tipo/confiança de cada checagem (sem provedor/modelo): é o que o
    administrador precisa para decidir a revisão. Ausente/ilegível -> None,
    nunca um valor inventado.
    """
    import json
    bruto = getattr(documento, "resumo_ia", None)
    if not bruto:
        return None
    try:
        dados = json.loads(bruto)
    except (TypeError, ValueError):
        return None
    if not isinstance(dados, dict):
        return None
    leituras = []
    for chave in ("checagem_1", "checagem_2"):
        checagem = dados.get(chave) or {}
        if isinstance(checagem, dict) and checagem.get("tipo"):
            leituras.append({
                "tipo": str(checagem["tipo"]),
                "confianca": checagem.get("confianca"),
            })
    if not leituras:
        return None
    return {
        "leituras": leituras,
        "acordo": bool(dados.get("acordo")),
        "motivo": dados.get("motivo_dupla_checagem"),
    }

def _serializar_documento(documento, ticker: str, tipo_ativo: str | None = None) -> dict:
    """Campos seguros e úteis para auditoria documental no painel."""
    origem, origem_url = _origem_documento(documento)
    return {
        "id": documento.id,
        "ticker": ticker,
        "tipo": documento.tipo_documento or "Não classificado",
        "data_publicacao": documento.data_publicacao.isoformat() if documento.data_publicacao else None,
        "status": documento.status_processamento or "SALVO",
        "atualizado_em": documento.data_atualizacao.isoformat() if documento.data_atualizacao else None,
        "assunto": documento.assunto or "",
        "assunto_exibicao": _assunto_exibicao(documento.assunto),
        "url": documento.url_pdf or "",
        "links": _links_documento(documento),
        "origin": origem,
        "origin_url": origem_url,
        "id_origem": str(documento.id_b3 or "") if getattr(documento, "id_b3", None) else "",
        "asset_type": tipo_ativo or getattr(getattr(documento, "ativo", None), "tipo", ""),
        "tem_resumo": bool(documento.resumo_ia),
        "leituras_ia": _leituras_ia_documento(documento),
    }


def _documentos_para_painel(ticker: str | None = None, status: str | None = None, limite: int = 100) -> list[dict]:
    """Consulta documental no Neon. Não baixa PDFs nem chama fontes externas."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos
    from sqlalchemy import func

    session = SessionDB()
    try:
        consulta = session.query(DocumentosQualitativos, Ativo.ticker, Ativo.tipo).join(Ativo, Ativo.id == DocumentosQualitativos.ativo_id)
        if ticker:
            consulta = consulta.filter(func.upper(Ativo.ticker) == ticker.upper())
        if status:
            consulta = consulta.filter(func.upper(DocumentosQualitativos.status_processamento) == status.upper())
        linhas = consulta.order_by(
            DocumentosQualitativos.data_publicacao.desc(),
            DocumentosQualitativos.id.desc(),
        ).limit(min(max(limite, 1), 200)).all()
        return [_serializar_documento(documento, ativo_ticker, getattr(ativo_tipo, "value", ativo_tipo)) for documento, ativo_ticker, ativo_tipo in linhas]
    finally:
        session.close()



def _cadastros_pendentes_para_painel(limite: int = 50) -> list[dict]:
    """Solicitações de cadastro aguardando decisão (bloco Precisa de você)."""
    from pipeline_dados.modelos_usuarios import STATUS_PENDENTE
    from pipeline_dados.repositorio_usuarios import RepositorioUsuarios

    repositorio = RepositorioUsuarios()
    pendentes = repositorio.listar_por_status(
        STATUS_PENDENTE, limite=min(max(int(limite), 1), 200))
    return [{
        "id": dto.id,
        "name": dto.nome or "Sem nome",
        "email": dto.email or "",
        "status": dto.status,
        "created_at": dto.criado_em.isoformat() if dto.criado_em else None,
        "favorites": repositorio.obter_favoritos_pendentes(dto.id),
    } for dto in pendentes]


def _pendencias_para_painel() -> dict:
    """As três filas que exigem decisão do administrador, numa chamada só.

    Cada fila é isolada: se uma fonte falhar, as outras continuam e a
    falha aparece em ``erros`` — o Início nunca quebra por uma fila só.
    """
    from services.pergunta_classificacao_fii import (
        listar_perguntas_pendentes,
    )

    filas = {}
    erros = {}
    fontes = {
        "documentos": lambda: _documentos_para_painel(
            status="AGUARDANDO_REVISAO", limite=50),
        "classificacoes": listar_perguntas_pendentes,
        "cadastros": _cadastros_pendentes_para_painel,
    }
    for nome, buscar in fontes.items():
        try:
            filas[nome] = buscar()
        except Exception:
            logger.exception("Fila de pendências %s indisponível", nome)
            filas[nome] = []
            erros[nome] = "Não foi possível consultar esta fila agora."
    return {
        "documentos": filas["documentos"],
        "classificacoes": filas["classificacoes"],
        "cadastros": filas["cadastros"],
        "total": sum(len(filas[nome]) for nome in fontes),
        "erros": erros,
    }

def _cobertura_documental() -> dict:
    """Resumo factual da base documental gravada no Neon."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import DocumentosQualitativos
    from sqlalchemy import func

    session = SessionDB()
    try:
        # Modelo por empresa (migração 0039): o documento pertence à
        # empresa e todos os tickers dela o veem (ON/PN/unit). Contar só
        # por ativo_id subcontava os irmãos — em 11/12/2026, 32 ações
        # diretas contra 41 via empresa. O braço por ativo_id cobre
        # linhas legadas sem empresa_id.
        from sqlalchemy import text as _text
        por_ativo = session.execute(_text(
            "SELECT a.id, COUNT(DISTINCT d.id) AS total FROM ativos a "
            "LEFT JOIN empresa_ativos ea ON ea.ativo_id=a.id "
            "LEFT JOIN documentos_qualitativos d "
            "ON d.ativo_id=a.id OR d.empresa_id=ea.empresa_id "
            "GROUP BY a.id")).all()
        por_status = dict(session.query(
            DocumentosQualitativos.status_processamento,
            func.count(DocumentosQualitativos.id),
        ).group_by(DocumentosQualitativos.status_processamento).all())
        ultimo = session.query(func.max(DocumentosQualitativos.data_atualizacao)).scalar()
        ativos_total = len(por_ativo)
        com_documento = sum(1 for item in por_ativo if int(item.total or 0) > 0)
        return {
            "assets_total": ativos_total,
            "assets_with_documents": com_documento,
            "assets_without_documents": max(0, ativos_total - com_documento),
            "documents_total": sum(int(valor or 0) for valor in por_status.values()),
            "saved_drive": int(por_status.get("SALVO_DRIVE", 0) or 0),
            "pending": int(por_status.get("PENDENTE", 0) or 0) + int(por_status.get("PENDENTE_ACAO", 0) or 0),
            "review": int(por_status.get("AGUARDANDO_REVISAO", 0) or 0),
            "last_document_event": ultimo.isoformat() if ultimo else None,
        }
    finally:
        session.close()


def _cobertura_conjunto() -> dict:
    """O que falta, por classe e dimensão, numa leitura só do Neon.

    Universo igual ao da Central: ``ativos`` (ações/FIIs) + instrumentos
    ativos ETF/BDR. Cada dimensão é isolada: se a fonte de uma falhar,
    ela volta com ``erro`` e as outras continuam — lacuna nunca vira
    zero disfarçado, e cobertura nunca é inventada.
    """
    from atualizador_documentos import SessionDB
    from sqlalchemy import text

    session = SessionDB()
    try:
        def tickers(sql: str) -> set[str]:
            return {str(linha[0]).upper() for linha in
                    session.execute(text(sql)).all() if linha[0]}

        universo: dict[str, list[str]] = {"ACAO": [], "FII": [],
                                          "ETF": [], "BDR": []}
        descritivos_instrumentos: set[str] = set()
        for ticker, tipo in session.execute(text(
                "SELECT ticker, tipo::text FROM ativos ORDER BY ticker")).all():
            if tipo in universo:
                universo[tipo].append(str(ticker).upper())
        for ticker, tipo, nome, setor in session.execute(text(
                "SELECT ticker, tipo, nome, setor FROM "
                "instrumentos_internacionais WHERE ativo=TRUE AND "
                "tipo IN ('ETF','BDR') ORDER BY ticker")).all():
            universo[tipo].append(str(ticker).upper())
            if nome and setor:
                descritivos_instrumentos.add(str(ticker).upper())

        # (id, rótulo, classes, SQL dos cobertos) — SQL devolve tickers.
        fontes = [
            # Documento é da empresa (migração 0039): ON/PN/unit da
            # mesma empresa compartilham o documento; contar só o
            # ticker representante (ativo_id) subcontava os irmãos
            # (32 em vez de 41 ações em 11/12/2026). O OR por ativo_id
            # cobre linhas legadas sem empresa_id.
            ("documentos_drive", "Documentos salvos no Drive", ("ACAO",),
             "SELECT DISTINCT a.ticker FROM ativos a "
             "LEFT JOIN empresa_ativos ea ON ea.ativo_id=a.id "
             "JOIN documentos_qualitativos d "
             "ON d.ativo_id=a.id OR d.empresa_id=ea.empresa_id WHERE "
             "d.status_processamento='SALVO_DRIVE'"),
            ("gerencial_drive", "Relatório gerencial no Drive", ("FII",),
             "SELECT DISTINCT a.ticker FROM ativos a "
             "LEFT JOIN empresa_ativos ea ON ea.ativo_id=a.id "
             "JOIN documentos_qualitativos d "
             "ON d.ativo_id=a.id OR d.empresa_id=ea.empresa_id WHERE "
             "d.status_processamento='SALVO_DRIVE' AND "
             "d.tipo_documento ILIKE '%gerencial%'"),
            ("lpa", "LPA (valuation)", ("ACAO",),
             "SELECT DISTINCT upper(ticker) FROM "
             "indicadores_valuation_ativos WHERE indicador='lpa' AND "
             "valor IS NOT NULL AND valor<>0"),
            ("vpa", "VPA (valuation)", ("ACAO",),
             "SELECT DISTINCT upper(ticker) FROM "
             "indicadores_valuation_ativos WHERE indicador='vpa' AND "
             "valor IS NOT NULL"),
            ("classificacao", "Classificação Papel/Tijolo/Híbrido/FOF",
             ("FII",),
             "SELECT DISTINCT a.ticker FROM ativos a JOIN "
             "evidencias_taxonomia_ativos e ON e.ativo_id=a.id WHERE "
             "e.aplicado=TRUE AND e.classe IS NOT NULL"),
            ("nome_setor", "Nome e setor", ("ACAO", "FII"),
             "SELECT DISTINCT upper(ticker) FROM ativos_catalogo WHERE "
             "nome_emissor IS NOT NULL AND setor IS NOT NULL"),
            ("preco_recente", "Preço no último fechamento", ("ACAO",),
             "SELECT DISTINCT a.ticker FROM ativos a JOIN snapshots_acoes s "
             "ON s.ativo_id=a.id AND s.preco IS NOT NULL AND "
             "s.data_referencia=(SELECT max(data_referencia) FROM "
             "snapshots_acoes)"),
            ("preco_recente", "Preço no último fechamento", ("FII",),
             "SELECT DISTINCT a.ticker FROM ativos a JOIN snapshots_fiis s "
             "ON s.ativo_id=a.id AND s.preco IS NOT NULL AND "
             "s.data_referencia=(SELECT max(data_referencia) FROM "
             "snapshots_fiis)"),
            ("preco_recente", "Preço coletado", ("ETF", "BDR"),
             "SELECT DISTINCT i.ticker FROM instrumentos_internacionais i "
             "JOIN observacoes_instrumentos_internacionais o ON "
             "o.instrumento_id=i.id AND o.fechamento IS NOT NULL WHERE "
             "i.ativo=TRUE"),
            ("proventos", "Proventos registrados", ("ACAO", "FII"),
             "SELECT DISTINCT upper(ticker) FROM proventos_ativos"),
        ]
        dimensoes: dict[str, list[dict]] = {classe: [] for classe in universo}

        def registrar(classe: str, dim_id: str, rotulo: str,
                      cobertos: set[str] | None, erro: str | None = None):
            total = len(universo[classe])
            if erro is not None:
                dimensoes[classe].append({
                    "id": dim_id, "rotulo": rotulo, "cobertos": None,
                    "total": total, "faltam": [], "erro": erro})
                return
            faltam = [t for t in universo[classe] if t not in cobertos]
            dimensoes[classe].append({
                "id": dim_id, "rotulo": rotulo,
                "cobertos": total - len(faltam), "total": total,
                "faltam": faltam})

        for dim_id, rotulo, classes, sql in fontes:
            try:
                cobertos = tickers(sql)
            except Exception:
                logger.exception("Cobertura %s indisponível", dim_id)
                session.rollback()
                for classe in classes:
                    registrar(classe, dim_id, rotulo, None,
                              "Não foi possível consultar esta dimensão agora.")
                continue
            for classe in classes:
                registrar(classe, dim_id, rotulo, cobertos)

        # Nome/setor de ETF/BDR vem do próprio cadastro do instrumento.
        for classe in ("ETF", "BDR"):
            registrar(classe, "nome_setor", "Nome e setor",
                      descritivos_instrumentos)
        # Logo: ação pela raiz de 4 letras, FII/ETF/BDR pelo ticker
        # completo — aceita as duas chaves, como o catálogo guarda.
        try:
            chaves_logo = tickers(
                "SELECT upper(ticker) FROM carteira_api.logo_drive_catalog")
        except Exception:
            logger.exception("Cobertura de logos indisponível")
            session.rollback()
            chaves_logo = None
        for classe in universo:
            if chaves_logo is None:
                registrar(classe, "logo", "Logo", None,
                          "Não foi possível consultar esta dimensão agora.")
            else:
                registrar(classe, "logo", "Logo", {
                    t for t in universo[classe]
                    if t in chaves_logo or t[:4] in chaves_logo})

        rotulos = {"ACAO": "Ações", "FII": "Fundos imobiliários",
                   "ETF": "ETFs", "BDR": "BDRs"}
        return {"classes": [
            {"classe": classe, "rotulo": rotulos[classe],
             "total": len(universo[classe]),
             "dimensoes": dimensoes[classe]}
            for classe in ("ACAO", "FII", "ETF", "BDR")]}
    finally:
        session.close()


def _saude_para_painel(agora: datetime | None = None) -> dict:
    """Veredito de saúde do Início: o robô está bem?

    Só sinais já gravados no Neon, cada um isolado: documentos (erro,
    pendente antigo, última movimentação), execuções registradas
    (última, última falha, em andamento), snapshots de fechamento e
    serviços externos (verificação com cache de 5 min). Erro de
    consulta vira motivo visível — nunca "tudo bem" falso. A agenda
    (cron-job.org) não é conhecida pelo backend: nada de inventar
    próximo horário; a tela mostra as últimas rodadas e declara isso.
    """
    from atualizador_documentos import SessionDB
    from sqlalchemy import text

    agora = agora or datetime.now()
    motivos: list[str] = []
    sinais: dict = {}
    session = SessionDB()
    consultas_ok = 0
    try:
        def consultar(nome: str, sql: str):
            nonlocal consultas_ok
            try:
                linhas = session.execute(text(sql)).all()
                consultas_ok += 1
                return linhas
            except Exception:
                logger.exception("Sinal de saúde %s indisponível", nome)
                session.rollback()
                sinais[nome] = {"erro": "Não foi possível consultar este sinal agora."}
                motivos.append(f"Não consegui verificar {nome} agora.")
                return None

        linhas = consultar(
            "documentos",
            "SELECT status_processamento, COUNT(*), "
            "MAX(data_atualizacao), MIN(data_atualizacao) "
            "FROM documentos_qualitativos GROUP BY status_processamento")
        if linhas is not None:
            por_status = {str(s): (int(n or 0), ultimo, primeiro)
                          for s, n, ultimo, primeiro in linhas}
            erros = sum(por_status.get(s, (0,))[0]
                        for s in ("ERRO_DOWNLOAD", "ERRO_DRIVE"))
            erro_desde = min(
                (por_status[s][2] for s in ("ERRO_DOWNLOAD", "ERRO_DRIVE")
                 if por_status.get(s, (0, None, None))[2]), default=None)
            pendentes = sum(por_status.get(s, (0,))[0]
                            for s in ("PENDENTE", "PENDENTE_ACAO"))
            pendente_desde = min(
                (por_status[s][2] for s in ("PENDENTE", "PENDENTE_ACAO")
                 if por_status.get(s, (0, None, None))[2]), default=None)
            ultimo_movimento = max(
                (v[1] for v in por_status.values() if v[1]), default=None)
            sinais["documentos"] = {
                "erros": erros,
                "erro_desde": erro_desde.isoformat() if erro_desde else None,
                "pendentes": pendentes,
                "pendente_desde": (pendente_desde.isoformat()
                                   if pendente_desde else None),
                "revisao": por_status.get("AGUARDANDO_REVISAO", (0,))[0],
                "ultimo_movimento": (ultimo_movimento.isoformat()
                                     if ultimo_movimento else None),
            }
            if erros:
                desde = (f" desde {erro_desde.strftime('%d/%m %H:%M')}"
                         if erro_desde else "")
                motivos.append(
                    f"{erros} documento(s) em erro{desde} — o retry diário "
                    "tenta de novo; se persistir, precisa de olhar.")
            if pendente_desde and (agora - pendente_desde).days >= 4:
                motivos.append(
                    f"Fila de documentos parada: pendente desde "
                    f"{pendente_desde.strftime('%d/%m')}.")

        linhas = consultar(
            "execucoes",
            "SELECT tipo, status, mensagem, iniciado_em, concluido_em "
            "FROM eventos_operacionais ORDER BY iniciado_em DESC LIMIT 20")
        if linhas is not None:
            def serializar(linha):
                if not linha:
                    return None
                tipo, status_, mensagem, iniciado, concluido = linha
                quando = concluido or iniciado
                return {"tipo": tipo, "status": status_,
                        "mensagem": (mensagem or "")[:160],
                        "quando": quando.isoformat() if quando else None}
            ultima = linhas[0] if linhas else None
            ultima_ok = next((l for l in linhas
                              if l[1] in ("SUCESSO_TOTAL", "CONCLUIDA")), None)
            ultima_falha = next((l for l in linhas
                                 if l[1] in ("FALHOU", "PARCIAL")), None)
            sinais["execucoes"] = {
                "ultima": serializar(ultima),
                "ultima_falha": serializar(ultima_falha),
                "em_andamento": sum(1 for l in linhas
                                    if l[1] == "EM_ANDAMENTO"),
            }
            if ultima_falha:
                quando_falha = ultima_falha[4] or ultima_falha[3]
                quando_ok = (ultima_ok[4] or ultima_ok[3]) if ultima_ok else None
                recente = quando_falha and (agora - quando_falha).total_seconds() < 72 * 3600
                sem_sucesso_depois = not quando_ok or quando_falha > quando_ok
                if recente and sem_sucesso_depois:
                    rotulo = ("falhou" if ultima_falha[1] == "FALHOU"
                              else "terminou parcial")
                    motivos.append(
                        f"Última execução registrada ({ultima_falha[0]}) "
                        f"{rotulo} em {quando_falha.strftime('%d/%m %H:%M')} "
                        "e nada concluiu com sucesso depois.")

        snapshots = {}
        for classe, tabela in (("acoes", "snapshots_acoes"),
                               ("fiis", "snapshots_fiis")):
            linhas = consultar(
                f"snapshot_{classe}",
                f"SELECT MAX(data_referencia), MAX(data_coleta) FROM {tabela}")
            if linhas is not None:
                referencia, coleta = linhas[0] if linhas else (None, None)
                snapshots[classe] = {
                    "referencia": referencia.isoformat() if referencia else None,
                    "coleta": coleta.isoformat() if coleta else None,
                }
                if referencia and (agora.date() - referencia).days > 5:
                    motivos.append(
                        f"Fechamento de {classe} parado: última referência "
                        f"{referencia.strftime('%d/%m')}.")
        if snapshots:
            sinais["snapshots"] = snapshots
    finally:
        session.close()

    externa = _saude_externa_atual()
    sinais["servicos"] = {
        "render": "ok",
        "neon": "ok" if consultas_ok else "error",
        "drive": externa.get("drive", "unknown"),
        "github": externa.get("github", "unknown"),
    }
    for nome, rotulo in (("drive", "Google Drive"),
                         ("github", "GitHub Actions")):
        if sinais["servicos"][nome] in ("error", "missing"):
            motivos.append(f"{rotulo} indisponível na última verificação.")

    if not consultas_ok:
        nivel, titulo = "problema", "Robô respondendo, mas o Neon não"
        motivos.insert(0, "Nenhum sinal do banco pôde ser consultado.")
    elif motivos:
        nivel, titulo = "atencao", "Robô de pé, com ponto de atenção"
    else:
        nivel, titulo = "ok", "Robô bem"
    return {
        "nivel": nivel,
        "titulo": titulo,
        "motivos": motivos,
        "sinais": sinais,
        "consultado_em": agora.isoformat(),
        "agenda_nota": ("A agenda fica no cron-job.org e o robô não a "
                        "conhece: aqui só as últimas rodadas registradas."),
    }


def _ultimas_execucoes_github(limite: int = 8) -> tuple[list[dict], str | None]:
    """Consulta o histórico de workflows sem disparar operação alguma."""
    import requests

    token = (os.environ.get("GITHUB_ACTIONS_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    repo = (os.environ.get("GITHUB_REPOSITORY") or "WandesonMarcone/robo-financeiro").strip()
    if not token:
        return [], "Token do GitHub não configurado no Render."
    resposta = requests.get(
        f"https://api.github.com/repos/{repo}/actions/runs?per_page=30",
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
        timeout=12,
    )
    if resposta.status_code != 200:
        return [], f"GitHub não respondeu ao histórico (HTTP {resposta.status_code})."
    permitidos = {
        "Atualização cíclica de ativos",
        "Atualização isolada de ativo",
        "Robô Financeiro",
        "Fechamento EOD de contingência",
        "Processamento documental diário",
        "Varredura FNET diária",
        "Coleta Tesouro Direto",
        "Coleta de séries macro",
        "Atualização de ETFs e BDRs",
    }
    linhas = []
    for item in resposta.json().get("workflow_runs", []):
        if item.get("name") not in permitidos:
            continue
        linhas.append({
            "workflow": item.get("name"), "status": item.get("status"),
            "conclusion": item.get("conclusion"),
            "started_at": item.get("run_started_at") or item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "title": item.get("display_title") or item.get("head_commit", {}).get("message") or "Execução",
            "url": item.get("html_url"),
        })
        if len(linhas) >= limite:
            break
    return linhas, None


@admin_api.route("/api/admin/status", methods=["GET"])
@exige_admin
def status():
    recentes = list(_TASKS.values())[-8:]
    recentes.reverse()
    pendentes = sum(1 for item in _TASKS.values() if item["status"] == "em_andamento")
    try:
        auditoria = _historico_para_painel(limite=8)
        if auditoria["operations"]:
            recentes = [{
                "id": item["id"], "action": item["type"],
                "label": item["message"] or item["type"], "target": item["ticker"],
                "status": {
                    "CONCLUIDA": "ok", "SUCESSO_TOTAL": "ok",
                    "PARCIAL": "parcial", "FALHOU": "falha",
                }.get(item["status"], "em_andamento"),
                "when": item["finished_at"] or item["started_at"] or "",
            } for item in auditoria["operations"]]
            pendentes = sum(1 for item in auditoria["operations"] if item["status"] == "EM_ANDAMENTO")
    except Exception:
        pass
    neon_ok = False
    try:
        _, base = _ativos_para_painel(limite=500)
        neon_ok = True
    except Exception:
        base = {"assets": "—", "acoes": "—", "fiis": "—", "documentos": "—"}
    return jsonify({
        "robot": "Online",
        "updated_at": datetime.now().strftime("Consulta %d/%m/%Y %H:%M"),
        "metrics": {"queue": pendentes, "pending_documents": base["pendentes"], "last_update": "Agora", **base},
        "services": {
            "render": "ok",
            "neon": "ok" if neon_ok else "error",
            **_saude_externa_atual(),
        },
        "recent": recentes,
    })


@admin_api.route("/api/admin/assets", methods=["GET"])
@exige_admin
def listar_ativos():
    """Lista o cadastro real e sua cobertura documental, sem coletar dados."""
    busca = str(request.args.get("q") or "").strip()
    tipo = str(request.args.get("type") or "").strip().upper()
    try:
        ativos, totais = _ativos_para_painel(busca=busca or None, tipo=tipo or None)
    except Exception:
        return jsonify({"message": "Não foi possível consultar o cadastro de ativos agora."}), 503
    return jsonify({"assets": ativos, "totals": totais})


@admin_api.route("/api/admin/users", methods=["GET"])
@exige_admin
def listar_usuarios():
    try:
        return jsonify({"users": _usuarios_para_painel()})
    except Exception:
        return jsonify({"message": "Não foi possível consultar usuários, favoritos e preferências agora."}), 503


@admin_api.route("/api/admin/assets/<ticker>", methods=["GET"])
@exige_admin
def detalhe_ativo(ticker: str):
    ticker = str(ticker or "").strip().upper()
    if not _TICKER.fullmatch(ticker):
        return jsonify({"message": "Ticker inválido."}), 400
    try:
        detalhe = _detalhe_ativo_para_painel(ticker)
    except Exception:
        return jsonify({"message": "Não foi possível carregar a ficha do ativo agora."}), 503
    if detalhe is None:
        return jsonify({"message": "Ativo não encontrado no cadastro-base."}), 404
    if detalhe.get("tipo") == "ACAO":
        from services.capital_emissor import resumo_capital
        detalhe["share_capital"] = resumo_capital(ticker)
    return jsonify(detalhe)


@admin_api.route("/api/admin/documents", methods=["GET"])
@exige_admin
def listar_documentos():
    ticker = str(request.args.get("ticker") or "").strip().upper()
    status = str(request.args.get("status") or "").strip().upper()
    busca = str(request.args.get("q") or "").strip().lower()
    if ticker and not _TICKER.fullmatch(ticker):
        return jsonify({"message": "Ticker inválido."}), 400
    try:
        documentos = _documentos_para_painel(ticker=ticker or None, status=status or None)
    except Exception:
        return jsonify({"message": "Não foi possível consultar os documentos no Neon agora."}), 503
    if busca:
        documentos = [doc for doc in documentos if busca in " ".join([
            doc["ticker"], doc["tipo"], doc["status"], doc["assunto"], doc["data_publicacao"] or "",
        ]).lower()]
    return jsonify({"documents": documentos, "total": len(documentos), "ticker": ticker or None})


@admin_api.route("/api/admin/document-types", methods=["GET"])
@exige_admin
def tipos_documento():
    """Catálogo idêntico ao usado nos botões de revisão do Telegram."""
    tipo_ativo = str(request.args.get("asset_type") or "FII").strip().upper()
    if tipo_ativo not in {"FII", "ACAO"}:
        return jsonify({"message": "Tipo de ativo inválido."}), 400
    from config import TIPOS_DOC_ACAO, TIPOS_DOC_FII
    catalogo = TIPOS_DOC_ACAO if tipo_ativo == "ACAO" else TIPOS_DOC_FII
    tipos = list(dict.fromkeys(nome for nome in catalogo.values() if nome))
    return jsonify({"asset_type": tipo_ativo, "types": tipos})


@admin_api.route("/api/admin/saude", methods=["GET"])
@exige_admin
def saude():
    """Veredito de saúde do Início, só leitura."""
    return jsonify(_saude_para_painel())


@admin_api.route("/api/admin/pendencias", methods=["GET"])
@exige_admin
def pendencias():
    """Bloco "Precisa de você": documentos, classificações e cadastros."""
    return jsonify(_pendencias_para_painel())


@admin_api.route("/api/admin/cobertura", methods=["GET"])
@exige_admin
def cobertura():
    """Cobertura de conjunto: o que falta por classe e dimensão."""
    try:
        return jsonify(_cobertura_conjunto())
    except Exception:
        logger.exception("Cobertura de conjunto indisponível")
        return jsonify({"message": "Não foi possível medir a cobertura no Neon."}), 503


@admin_api.route("/api/admin/operations", methods=["GET"])
@exige_admin
def operacoes():
    try:
        cobertura = _cobertura_documental()
    except Exception:
        return jsonify({"message": "Não foi possível medir a cobertura documental no Neon."}), 503
    execucoes, erro_github = _ultimas_execucoes_github()
    return jsonify({"coverage": cobertura, "workflow_runs": execucoes, "github_error": erro_github})


@admin_api.route("/api/admin/history", methods=["GET"])
@exige_admin
def historico():
    """Auditoria persistente de tarefas, varreduras, erros e notificações."""
    try:
        return jsonify(_historico_para_painel(limite=40))
    except Exception:
        return jsonify({"message": "O histórico ainda não foi inicializado no Neon."}), 503


def _notificacoes_documentais_para_painel(limite: int = 12) -> list[dict]:
    """Resumos persistentes das últimas coletas, com acesso aos documentos."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import EventoOperacional

    tipos = (
        "VARREDURA_FNET", "VARREDURA_DOCUMENTOS_ACOES",
        "forcar_documentos", "forcar_fiis", "forcar_docs_acoes",
    )
    session = SessionDB()
    try:
        eventos = (
            session.query(EventoOperacional)
            .filter(EventoOperacional.tipo.in_(tipos))
            .order_by(EventoOperacional.iniciado_em.desc())
            .limit(min(max(limite, 1), 30))
            .all()
        )
        saida = []
        for evento in eventos:
            detalhes = _detalhes_evento(evento.detalhes)
            resultado = detalhes.get("resultado") if isinstance(detalhes.get("resultado"), dict) else detalhes
            documentos = list(resultado.get("documentos") or [])
            # A coleta ainda aparece mesmo sem novidade: isso permite saber que
            # a execução terminou sem documentos novos, em vez de parecer falha.
            saida.append({
                "id": evento.id,
                "type": evento.tipo,
                "status": evento.status,
                "message": evento.mensagem,
                "started_at": evento.iniciado_em.isoformat() if evento.iniciado_em else None,
                "finished_at": evento.concluido_em.isoformat() if evento.concluido_em else None,
                "new_documents": int(resultado.get("novos") or len(documentos) or 0),
                "documents": documentos[:120],
            })
        return saida
    finally:
        session.close()


@admin_api.route("/api/admin/document-notifications", methods=["GET"])
@exige_admin
def notificacoes_documentais():
    try:
        itens = _notificacoes_documentais_para_painel()
        return jsonify({
            "notifications": itens,
            "new_documents_total": sum(item["new_documents"] for item in itens),
        })
    except Exception:
        return jsonify({"message": "Não foi possível consultar as notificações documentais no Neon."}), 503


@admin_api.route("/api/admin/alerts", methods=["GET"])
@exige_admin
def alertas():
    try:
        return jsonify({"alerts": _alertas_para_painel()})
    except Exception:
        return jsonify({"message": "Não foi possível consultar os eventos de alerta no Neon."}), 503


@admin_api.route("/api/admin/market", methods=["GET"])
@exige_admin
def mercado():
    """Séries oficiais e histórico curto para a Central, sem acionar coleta."""
    try:
        from services.painel_mercado import resumo_mercado
        return jsonify(resumo_mercado())
    except Exception:
        return jsonify({"message": "Não foi possível consultar as séries de mercado no Neon."}), 503


@admin_api.route("/api/admin/settings/document-window", methods=["GET", "POST"])
@exige_admin
def configuracao_janela_documental():
    """Legado (item 40): janela global espelhada nas regras por classe.

    O painel da Central configura dias por classe em document-rules;
    este endpoint continua por compatibilidade e reflete o valor nas
    duas classes, sem virar um teto escondido.
    """
    from services.configuracoes_sistema import (
        JANELA_DOCUMENTOS_MAXIMA,
        JANELA_DOCUMENTOS_MINIMA,
        definir_janela_documentos_dias,
        obter_janela_documentos_dias,
    )

    if request.method == "GET":
        return jsonify({
            "days": obter_janela_documentos_dias(),
            "min_days": JANELA_DOCUMENTOS_MINIMA,
            "max_days": JANELA_DOCUMENTOS_MAXIMA,
        })
    try:
        resultado = definir_janela_documentos_dias((request.get_json(silent=True) or {}).get("days"))
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400
    except Exception:
        logger.exception("Falha ao salvar janela documental")
        return jsonify({"message": "Não foi possível salvar a janela documental no Neon."}), 503
    return jsonify({
        **resultado,
        "min_days": JANELA_DOCUMENTOS_MINIMA,
        "max_days": JANELA_DOCUMENTOS_MAXIMA,
        "message": f"Janela documental alterada para {resultado['days']} dias.",
    })


@admin_api.route("/api/admin/settings/document-types", methods=["GET", "POST"])
@exige_admin
def configuracao_tipos_documentais():
    """Legado (item 40): tipos globais refletidos nas regras por classe.

    O painel da Central configura tipos por classe em document-rules;
    este endpoint continua por compatibilidade.
    """
    from services.configuracoes_sistema import (
        TIPOS_DOCUMENTOS_PADRAO, definir_tipos_documentos, obter_tipos_documentos,
    )
    if request.method == "GET":
        return jsonify({"types": obter_tipos_documentos(), "available": TIPOS_DOCUMENTOS_PADRAO})
    try:
        tipos = definir_tipos_documentos((request.get_json(silent=True) or {}).get("types"))
    except Exception:
        logger.exception("Falha ao salvar tipos documentais")
        return jsonify({"message": "Não foi possível salvar os tipos documentais no Neon."}), 503
    return jsonify({"types": tipos, "message": "Tipos documentais atualizados."})


@admin_api.route("/api/admin/settings/document-rules", methods=["GET", "POST"])
@exige_admin
def configuracao_regras_documentais():
    from services.configuracoes_sistema import (
        JANELA_DOCUMENTOS_MAXIMA, JANELA_DOCUMENTOS_MINIMA,
        definir_regras_documentos, obter_regras_documentos,
        TIPOS_DOCUMENTOS_PADRAO,
    )
    if request.method == "GET":
        return jsonify({"rules": obter_regras_documentos(), "available": TIPOS_DOCUMENTOS_PADRAO,
                        "min_days": JANELA_DOCUMENTOS_MINIMA, "max_days": JANELA_DOCUMENTOS_MAXIMA})
    try:
        regras = definir_regras_documentos((request.get_json(silent=True) or {}).get("rules"))
    except (TypeError, ValueError) as exc:
        return jsonify({"message": str(exc)}), 400
    except Exception:
        logger.exception("Falha ao salvar regras documentais")
        return jsonify({"message": "Não foi possível salvar as regras documentais no Neon."}), 503
    return jsonify({"rules": regras, "message": "Regras documentais atualizadas."})


@admin_api.route("/api/admin/settings/market-alerts", methods=["GET", "POST"])
@exige_admin
def configuracao_alertas_mercado():
    """Consulta e salva limites dos alertas sem disparar nenhuma coleta."""
    from services.configuracoes_alertas import (
        CLASSES_ALERTAS, CONFIGURACAO_PADRAO, definir_configuracao_alertas,
        obter_configuracao_alertas,
    )
    if request.method == "GET":
        return jsonify({
            "config": obter_configuracao_alertas(),
            "classes": list(CLASSES_ALERTAS),
            "defaults": CONFIGURACAO_PADRAO,
        })
    try:
        configuracao = definir_configuracao_alertas(
            (request.get_json(silent=True) or {}).get("config")
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"message": str(exc)}), 400
    except Exception:
        logger.exception("Falha ao salvar configuração de alertas de mercado")
        return jsonify({"message": "Não foi possível salvar os alertas de mercado no Neon."}), 503
    return jsonify({"config": configuracao, "message": "Alertas de mercado atualizados."})


@admin_api.route("/api/admin/instruments", methods=["GET"])
@exige_admin
def instrumentos_internacionais():
    """Instrumentos cotados têm cadastro e métricas próprios por classe."""
    from atualizador_documentos import SessionDB
    from sqlalchemy import text
    sessao = SessionDB()
    try:
        tipo = str(request.args.get("type") or "").upper().strip()
        if tipo and tipo not in {"ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"}:
            return jsonify({"message": "Tipo inválido."}), 400
        linhas = sessao.execute(text("""
          WITH ultima AS (
            SELECT DISTINCT ON (instrumento_id) instrumento_id, referencia_em, fechamento,
              variacao_percentual, volume, fonte, qualidade_fonte
            FROM observacoes_instrumentos_internacionais
            ORDER BY instrumento_id, referencia_em DESC
          )
          SELECT i.ticker,i.tipo,i.nome,i.simbolo_exterior,i.indice_referencia,i.gestora,i.moeda_origem,
            i.atualizado_em,u.referencia_em,u.fechamento,u.variacao_percentual,u.volume,u.fonte,u.qualidade_fonte
          FROM instrumentos_internacionais i LEFT JOIN ultima u ON u.instrumento_id=i.id
          WHERE i.ativo=TRUE AND (:tipo='' OR i.tipo=:tipo)
          ORDER BY i.tipo,i.ticker
        """), {"tipo": tipo}).mappings().all()
        return jsonify({"instruments": [{**dict(l), "referencia_em": l["referencia_em"].isoformat() if l["referencia_em"] else None,
                          "atualizado_em": l["atualizado_em"].isoformat() if l["atualizado_em"] else None} for l in linhas]})
    except Exception:
        logger.exception("Falha ao listar ETFs/BDRs no painel")
        return jsonify({"message": "Não foi possível carregar ETFs/BDRs neste momento. O Neon possui a base; consulte o log técnico da API."}), 503
    finally:
        sessao.close()


@admin_api.route("/api/admin/instruments/<ticker>", methods=["GET"])
@exige_admin
def detalhe_instrumento_internacional(ticker):
    from atualizador_documentos import SessionDB
    from sqlalchemy import text
    sessao = SessionDB()
    try:
        item = sessao.execute(text("SELECT * FROM instrumentos_internacionais WHERE ticker=:ticker"), {"ticker": ticker.upper()}).mappings().first()
        if not item:
            return jsonify({"message": "Instrumento não encontrado."}), 404
        metricas = sessao.execute(text("""
          SELECT chave, valor_numerico, valor_texto, unidade, fonte, qualidade_fonte, referencia_em, bloqueado
          FROM metricas_instrumentos_internacionais WHERE instrumento_id=:id ORDER BY chave
        """), {"id": item["id"]}).mappings().all()
        historico = sessao.execute(text("""
          SELECT referencia_em,fechamento,variacao_percentual,volume,fonte,qualidade_fonte
          FROM observacoes_instrumentos_internacionais
          WHERE instrumento_id=:id ORDER BY referencia_em DESC LIMIT 90
        """), {"id": item["id"]}).mappings().all()
        return jsonify({"instrument": {**dict(item), "criado_em": item["criado_em"].isoformat(), "atualizado_em": item["atualizado_em"].isoformat()},
                        "metrics": [{**dict(m), "referencia_em": m["referencia_em"].isoformat() if m["referencia_em"] else None} for m in metricas],
                        "history": [{**dict(h), "referencia_em": h["referencia_em"].isoformat() if h["referencia_em"] else None} for h in historico]})
    except Exception:
        return jsonify({"message": "Não foi possível consultar a ficha do instrumento."}), 503
    finally:
        sessao.close()


@admin_api.route("/api/admin/opportunities/stocks", methods=["GET"])
@exige_admin
def oportunidades_acoes():
    """Retorna a triagem explicável persistida pelo workflow de oportunidades."""
    from atualizador_documentos import SessionDB
    from sqlalchemy import text

    limite = min(max(int(request.args.get("limit", 100)), 1), 500)
    elegiveis = str(request.args.get("eligible", "true")).lower() not in {"0", "false", "nao"}
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT ticker, classe, referencia_em, score, elegivel, motivos, criterios,
                   fonte, criado_em
            FROM oportunidades_triagem
            WHERE (:elegiveis = FALSE OR elegivel = TRUE)
            ORDER BY referencia_em DESC, score DESC NULLS LAST, ticker
            LIMIT :limite
        """), {"elegiveis": elegiveis, "limite": limite}).mappings().all()
        itens = []
        for linha in linhas:
            item = dict(linha)
            for chave in ("referencia_em", "criado_em"):
                if item.get(chave):
                    item[chave] = item[chave].isoformat()
            itens.append(item)
        return jsonify({
            "class": "ACAO",
            "opportunities": itens,
            "criteria": {
                "description": "Triagem de ações brasileiras por múltiplos, rentabilidade e liquidez. Os limites registrados em cada linha são os efetivamente usados pelo workflow.",
                "fields": ["pl", "pvp", "dy", "roe", "liquidez_2m"],
                "source": "oportunidades_triagem",
            },
        })
    except Exception:
        logger.exception("Falha ao consultar oportunidades de ações no painel")
        return jsonify({"message": "Não foi possível consultar as oportunidades de ações agora."}), 503
    finally:
        sessao.close()


@admin_api.route("/api/admin/opportunities/instruments", methods=["GET"])
@exige_admin
def oportunidades_instrumentos_internacionais():
    """Triagem explicável; candidatos não são recomendação de investimento."""
    tipo = str(request.args.get("type") or "").upper().strip() or None
    if tipo is not None and tipo not in {"ETF", "BDR", "CRIPTO", "MOEDA"}:
        return jsonify({"message": "Classe inválida. Use ETF, BDR, CRIPTO ou MOEDA."}), 400
    try:
        from services.coletor_etfs_bdrs import listar_oportunidades_instrumentos
        itens = listar_oportunidades_instrumentos(tipo=tipo)
        return jsonify({
            "type": tipo or "TODOS",
            "opportunities": itens,
            "criteria": "Dados recentes, liquidez mínima, distância da máxima e limite de volatilidade. Triagem, não recomendação.",
        })
    except Exception:
        return jsonify({"message": "Não foi possível calcular as oportunidades agora."}), 503


@admin_api.route("/api/admin/sources", methods=["GET"])
@exige_admin
def fontes():
    return jsonify(_fontes_para_painel())


@admin_api.route("/api/admin/commands", methods=["POST"])
@exige_admin
def executar_comando():
    dados = request.get_json(silent=True) or {}
    action = str(dados.get("action") or "").strip()
    ticker = str(dados.get("ticker") or "").strip().upper()
    periodo = str(dados.get("period") or "").strip()
    documento_id = dados.get("document_id")
    tipo_instrumento = str(dados.get("instrument_type") or "").strip().upper()
    simbolo_exterior = str(dados.get("external_symbol") or "").strip().upper() or None
    tipo_ativo = str(dados.get("asset_type") or tipo_instrumento or "").strip().upper()
    if ticker and not _TICKER.fullmatch(ticker):
        return jsonify({"message": "Ticker inválido."}), 400

    if action == "buscar_oportunidades":
        from services.github_actions import disparar_oportunidades_unificadas
        from services.historico_operacional import iniciar_evento, registrar_progresso, concluir_evento
        evento_id = iniciar_evento(
            action, origem="PAINEL_ADMIN",
            mensagem="Varredura completa de oportunidades",
            detalhes={"workflow": "mercado-oportunidades.yml", "modo": "oportunidades"},
        )
        registrar_progresso(evento_id, "Solicitando varredura unificada ao GitHub Actions.")
        ok, mensagem = disparar_oportunidades_unificadas()
        if not ok:
            concluir_evento(evento_id, sucesso=False, mensagem=mensagem, erro="GITHUB_ACTIONS_DISPATCH_FAILED")
            return jsonify({"message": mensagem}), 502
        registrar_progresso(evento_id, "Workflow aceito pelo GitHub. Ações e FIIs serão processados no mesmo ciclo.")
        threading.Thread(
            target=_monitorar_atualizacao_isolada,
            args=(evento_id, "", datetime.now().timestamp()),
            kwargs={
                "workflow": "mercado-oportunidades.yml",
                "mensagem_sucesso": "Varredura de oportunidades concluída no GitHub Actions. Ações e FIIs atualizados.",
            },
            daemon=True,
        ).start()
        return jsonify({
            "message": "Varredura de ações e FIIs enviada ao GitHub Actions. O histórico acompanhará a conclusão.",
            "task_id": evento_id,
        }), 202
    if action == "buscar_documentos_workflow":
        from services.configuracoes_sistema import (
            TIPOS_DOCUMENTOS_PADRAO,
            definir_regras_documentos,
            normalizar_janela_documentos_dias,
            obter_regras_documentos,
        )
        classes = dados.get("asset_classes") or []
        if not isinstance(classes, list):
            return jsonify({"message": "Selecione Ações, FIIs ou as duas classes."}), 400
        classes = list(dict.fromkeys(str(item or "").strip().upper() for item in classes))
        if not classes or any(item not in {"ACAO", "FII"} for item in classes):
            return jsonify({"message": "Selecione Ações, FIIs ou as duas classes."}), 400
        try:
            dias = normalizar_janela_documentos_dias(dados.get("days"))
        except ValueError as exc:
            return jsonify({"message": str(exc)}), 400
        enviados = dados.get("document_types") or {}
        if not isinstance(enviados, dict):
            return jsonify({"message": "Selecione os tipos de documento desejados."}), 400

        def chave_tipo(valor):
            import unicodedata
            texto = unicodedata.normalize("NFKD", str(valor or ""))
            return "".join(c for c in texto if not unicodedata.combining(c)).strip().casefold()

        regras = obter_regras_documentos()
        resumo_tipos = {}
        for classe in classes:
            catalogo = {chave_tipo(item): item for item in TIPOS_DOCUMENTOS_PADRAO[classe]}
            solicitados = enviados.get(classe) or []
            if not isinstance(solicitados, list):
                return jsonify({"message": f"Tipos inválidos para {classe}."}), 400
            tipos = []
            for item in solicitados:
                canonico = catalogo.get(chave_tipo(item))
                if not canonico:
                    return jsonify({"message": f"O tipo '{item}' não pertence ao catálogo de {classe}."}), 400
                if canonico not in tipos:
                    tipos.append(canonico)
            if not tipos:
                nome = "Ações" if classe == "ACAO" else "FIIs"
                return jsonify({"message": f"Selecione ao menos um tipo de documento para {nome}."}), 400
            regras[classe] = {"days": dias, "types": tipos}
            resumo_tipos[classe] = tipos
        try:
            # Item 40: só as regras por classe; a janela global é
            # espelho derivado, nunca uma segunda configuração.
            definir_regras_documentos(regras)
        except Exception:
            logger.exception("Falha ao salvar a configuração da busca documental")
            return jsonify({"message": "Não foi possível salvar a configuração documental no Neon."}), 503

        from services.github_actions import disparar_busca_documentos
        from services.historico_operacional import iniciar_evento, registrar_progresso, concluir_evento
        nomes = " e ".join("ações" if item == "ACAO" else "FIIs" for item in classes)
        evento_id = iniciar_evento(
            action, origem="PAINEL_ADMIN",
            mensagem=f"Busca de documentos de {nomes} — últimos {dias} dias",
            detalhes={
                "workflow": "varredura-fnet-diaria.yml", "modo": "descobrir",
                "classes": classes, "days": dias, "document_types": resumo_tipos,
            },
        )
        registrar_progresso(evento_id, "Configuração salva. Solicitando o workflow documental ao GitHub Actions.")
        ok, mensagem = disparar_busca_documentos(classes)
        if not ok:
            concluir_evento(evento_id, sucesso=False, mensagem=mensagem, erro="GITHUB_ACTIONS_DISPATCH_FAILED")
            return jsonify({"message": mensagem}), 502
        registrar_progresso(evento_id, "Workflow aceito. A descoberta usará somente as classes, os tipos e a janela selecionados.")
        threading.Thread(
            target=_monitorar_atualizacao_isolada,
            args=(evento_id, "", datetime.now().timestamp()),
            kwargs={
                "workflow": "varredura-fnet-diaria.yml",
                "max_tentativas": 70,
                "mensagem_sucesso": "Busca documental concluída no GitHub Actions. Consulte os documentos e o histórico.",
            },
            daemon=True,
        ).start()
        return jsonify({
            "message": f"Busca de documentos de {nomes} enviada para o workflow. Janela: {dias} dias.",
            "task_id": evento_id,
        }), 202
    if action == "status":
        return jsonify({"message": "Status atualizado."})
    if action == "registrar_instrumento":
        if not ticker or tipo_instrumento not in {"ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"}:
            return jsonify({"message": "Informe ticker e uma classe de mercado válida."}), 400
        try:
            from services.coletor_etfs_bdrs import registrar_instrumento
            item = registrar_instrumento(ticker, tipo_instrumento, simbolo_exterior)
            return jsonify({"message": f"{item['ticker']} cadastrado como {item['tipo']}. Use Atualizar para buscar o primeiro histórico."})
        except Exception:
            return jsonify({"message": "Não foi possível cadastrar: confirme que a migração 0016 foi aplicada no Neon."}), 503
    if action == "adicionar_ativo_acompanhado":
        if not ticker or tipo_ativo not in {"ACAO", "FII", "ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"}:
            return jsonify({"message": "Informe ticker e uma classe de ativo válida."}), 400
        if tipo_ativo in {"ETF", "BDR", "CRIPTO", "MOEDA", "INDICE", "COMMODITY"}:
            try:
                from services.coletor_etfs_bdrs import registrar_instrumento
                item = registrar_instrumento(ticker, tipo_ativo, simbolo_exterior)
                return jsonify({"message": f"{item['ticker']} incluído como {item['tipo']}. Atualize a categoria para buscar a primeira referência."})
            except Exception:
                logger.exception("Falha ao cadastrar instrumento internacional")
                return jsonify({"message": "Não foi possível cadastrar o instrumento."}), 503
        try:
            import config
            from modules.utils import conectar_gspread
            aba_nome = "BD_FIIs" if tipo_ativo == "FII" else "BD_Acoes"
            planilha = conectar_gspread().open_by_url(config.SPREADSHEET_URL)
            aba = planilha.worksheet(aba_nome)
            linhas = aba.get_all_values()
            existentes = {str(linha[0]).strip().upper() for linha in linhas[1:] if linha}
            if ticker in existentes:
                return jsonify({"message": f"{ticker} já está acompanhado em {aba_nome}."})
            aba.update(f"A{len(linhas) + 1}", [[ticker]])
            if tipo_ativo == "ACAO":
                # Ação nova ganha fundamentos sem esperar o trimestre:
                # dispara a coleta do ticker agora (o Render tem a
                # credencial de dispatch). Se falhar, a sincronização da
                # planilha enfileira e a rodada diária de segurança coleta.
                from services.github_actions import disparar_fundamentos_valuation

                ok, _mensagem = disparar_fundamentos_valuation(ticker)
                if ok:
                    return jsonify({"message": f"{ticker} incluído em {aba_nome} e coleta de fundamentos enfileirada. O próximo ciclo de atualização preencherá os demais dados e ele aparecerá na Central."})
            if tipo_ativo == "FII":
                # FII novo entra nas coletas dele de imediato: informes
                # mensais (dados financeiros) agora, sem esperar o dia
                # 13; documentos na descoberta FNET seguinte.
                from services.github_actions import disparar_informes_fiis

                ok, _mensagem = disparar_informes_fiis()
                if ok:
                    return jsonify({"message": f"{ticker} incluído em {aba_nome} e coleta de informes enfileirada. O próximo ciclo de atualização preencherá os demais dados e ele aparecerá na Central."})
            return jsonify({"message": f"{ticker} incluído em {aba_nome}. O próximo ciclo de atualização preencherá os dados e ele aparecerá na Central."})
        except Exception:
            logger.exception("Falha ao incluir ativo na planilha")
            return jsonify({"message": "Não foi possível incluir o ativo na planilha agora."}), 503
    if action == "cadastrar_base_inicial_instrumentos":
        try:
            from services.coletor_etfs_bdrs import cadastrar_base_inicial
            resultado = cadastrar_base_inicial()
            return jsonify({"message": f"Base inicial cadastrada: {resultado['quantidade']} instrumentos. Atualize-os para buscar a primeira referência."})
        except Exception:
            return jsonify({"message": "Não foi possível cadastrar a base inicial multiclasse."}), 503
    if action == "atualizar_instrumento":
        if not ticker:
            return jsonify({"message": "Informe o ticker do instrumento."}), 400
        from services.coletor_etfs_bdrs import coletar_instrumento
        tarefa = _registrar_tarefa(action, f"Atualização de instrumento: {ticker}", ticker)
        _executar_em_background(tarefa, coletar_instrumento, ticker, tipo_instrumento or None, simbolo_exterior)
        return jsonify({"message": f"Atualização de {ticker} iniciada; origem e qualidade aparecerão na ficha.", "task_id": tarefa}), 202
    if action == "atualizar_instrumentos":
        from services.coletor_etfs_bdrs import coletar_instrumentos_ativos
        tarefa = _registrar_tarefa(action, "Atualização dos instrumentos cadastrados")
        _executar_em_background(tarefa, coletar_instrumentos_ativos, 30)
        return jsonify({"message": "Atualização de até 30 instrumentos cadastrados iniciada.", "task_id": tarefa}), 202
    if action == "salvar_classificacao_manual":
        if not ticker:
            return jsonify({"message": "Informe o ticker do ativo."}), 400
        valores = {
            nome: " ".join(str(dados.get(nome) or "").split()).strip() or None
            for nome in ("classe", "segmento", "estrategia")
        }
        if not any(valores.values()):
            return jsonify({"message": "Informe ao menos uma classificação manual."}), 400
        if any(valor and len(valor) > 160 for valor in valores.values()):
            return jsonify({"message": "Cada campo de classificação aceita até 160 caracteres."}), 400
        from sqlalchemy import text
        from atualizador_documentos import SessionDB
        from pipeline_dados.banco_dados import Ativo
        session = SessionDB()
        try:
            ativo = session.query(Ativo).filter(func.upper(Ativo.ticker) == ticker).first()
            if not ativo:
                return jsonify({"message": "Ativo não encontrado no cadastro-base."}), 404
            session.execute(text(
                "INSERT INTO sobreposicoes_manuais_ativos "
                "(ativo_id, classe, segmento, estrategia, bloqueado, origem, atualizado_em) "
                "VALUES (:ativo_id, :classe, :segmento, :estrategia, TRUE, 'PAINEL_ADMIN', NOW()) "
                "ON CONFLICT (ativo_id) DO UPDATE SET classe = EXCLUDED.classe, "
                "segmento = EXCLUDED.segmento, estrategia = EXCLUDED.estrategia, "
                "bloqueado = TRUE, origem = 'PAINEL_ADMIN', atualizado_em = NOW()"
            ), {"ativo_id": ativo.id, **valores})
            session.commit()
            return jsonify({"message": f"Classificação manual de {ticker} salva e bloqueada contra sobrescrita automática."})
        except Exception:
            session.rollback()
            return jsonify({"message": "A estrutura de classificação manual ainda não está disponível no Neon."}), 503
        finally:
            session.close()
    if action == "salvar_indicador_manual":
        chave = re.sub(r"[^a-z0-9_]", "", str(dados.get("chave") or "").lower().replace(" ", "_"))
        valor = " ".join(str(dados.get("valor") or "").split()).strip()
        fonte = " ".join(str(dados.get("fonte") or "").split()).strip()
        referencia = str(dados.get("data_referencia") or "").strip() or None
        if not ticker or not chave or not valor or not fonte:
            return jsonify({"message": "Ticker, indicador, valor e fonte são obrigatórios."}), 400
        from sqlalchemy import text, func
        from atualizador_documentos import SessionDB
        from pipeline_dados.banco_dados import Ativo
        session = SessionDB()
        try:
            ativo = session.query(Ativo).filter(func.upper(Ativo.ticker) == ticker).first()
            if not ativo:
                return jsonify({"message": "Ativo não encontrado no cadastro-base."}), 404
            session.execute(text("""
                INSERT INTO indicadores_manuais_ativos (ativo_id, chave, valor_texto, fonte, data_referencia, bloqueado, atualizado_em)
                VALUES (:ativo_id, :chave, :valor, :fonte, CAST(:referencia AS DATE), TRUE, NOW())
                ON CONFLICT (ativo_id, chave) DO UPDATE SET valor_texto=EXCLUDED.valor_texto, fonte=EXCLUDED.fonte,
                data_referencia=EXCLUDED.data_referencia, bloqueado=TRUE, atualizado_em=NOW()
            """), {"ativo_id": ativo.id, "chave": chave, "valor": valor, "fonte": fonte, "referencia": referencia})
            session.commit()
            return jsonify({"message": f"Indicador manual '{chave}' salvo e bloqueado."})
        except Exception:
            session.rollback()
            return jsonify({"message": "Não foi possível salvar o indicador manual."}), 502
        finally:
            session.close()
    if action == "atualizar_ativo":
        if not ticker:
            return jsonify({"message": "Informe o ticker do ativo."}), 400
        from services.github_actions import disparar_atualizacao_isolada
        from services.historico_operacional import iniciar_evento, registrar_progresso
        evento_id = iniciar_evento(action, origem="PAINEL_ADMIN", ticker=ticker,
                                   mensagem=f"Atualização isolada de {ticker}")
        registrar_progresso(evento_id, "Solicitando workflow de atualização isolada ao GitHub Actions.")
        ok, mensagem = disparar_atualizacao_isolada(ticker)
        if not ok:
            from services.historico_operacional import concluir_evento
            concluir_evento(evento_id, sucesso=False, mensagem=mensagem,
                            erro="GITHUB_ACTIONS_DISPATCH_FAILED")
            return jsonify({"message": mensagem}), 502
        registrar_progresso(evento_id, "Disparo aceito pelo GitHub. Aguardando o início do workflow para confirmar o resultado real.")
        threading.Thread(target=_monitorar_atualizacao_isolada, args=(evento_id, ticker, datetime.now().timestamp()), daemon=True).start()
        return jsonify({
            "message": "Atualização enviada ao GitHub Actions. O histórico mostrará o andamento e só marcará concluída após o workflow terminar.",
            "task_id": evento_id,
        }), 202
    if action == "coletar_fundamentos_valuation":
        if not ticker:
            return jsonify({"message": "Informe o ticker da ação ou do FII."}), 400
        try:
            anos = max(3, min(int(periodo or 5), 5))
        except ValueError:
            return jsonify({"message": "Escolha um histórico de 3, 4 ou 5 anos."}), 400
        from services.github_actions import disparar_fundamentos_valuation
        from services.historico_operacional import iniciar_evento, registrar_progresso, concluir_evento
        evento_id = iniciar_evento(
            action, origem="PAINEL_ADMIN", ticker=ticker,
            mensagem=f"Coleta de fundamentos de {ticker} — {anos} anos",
            detalhes={"anos": anos, "workflow": "fundamentos-valuation.yml"},
        )
        registrar_progresso(evento_id, "Solicitando coleta isolada ao GitHub Actions.")
        ok, mensagem = disparar_fundamentos_valuation(ticker, anos)
        if not ok:
            concluir_evento(evento_id, sucesso=False, erro=mensagem)
            return jsonify({"message": mensagem}), 503
        registrar_progresso(
            evento_id,
            "Workflow aceito. A coleta seguirá fonte oficial, planilha e depois Neon.",
        )
        threading.Thread(
            target=_monitorar_atualizacao_isolada,
            args=(evento_id, ticker, datetime.now().timestamp()),
            kwargs={
                "workflow": "fundamentos-valuation.yml",
                "max_tentativas": 110,
                "mensagem_sucesso": "Fundamentos coletados. Consulte a cobertura dos métodos e os dados históricos do ativo.",
            },
            daemon=True,
        ).start()
        return jsonify({
            "message": f"Coleta de {anos} anos para {ticker} enviada. Acompanhe o workflow e depois consulte a cobertura dos métodos.",
            "task_id": evento_id,
        }), 202
    if action == "forcar_documentos":
        if not ticker:
            return jsonify({"message": "Informe o ticker do ativo."}), 400
        tarefa = _registrar_tarefa(action, f"Busca documental de {ticker}", ticker)
        _executar_em_background(tarefa, _coletar_documentos_isolados, ticker, periodo)
        return jsonify({"message": f"Busca documental de {ticker} iniciada.", "task_id": tarefa}), 202
    if action == "forcar_varredura":
        from services.configuracoes_sistema import obter_janela_documentos_dias
        # Varredura FNET é de FIIs: teto é a janela FII do painel (item 40).
        limite = obter_janela_documentos_dias(classe="FII")
        try:
            dias = int(periodo or limite)
            if not 1 <= dias <= limite:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"message": f"Informe um período entre 1 e {limite} dias para a varredura FNET."}), 400
        tarefa = _registrar_tarefa(action, f"Varredura de documentos FNET — últimos {dias} dias")
        _executar_em_background(tarefa, _varrer_fnet_pelo_painel, dias)
        return jsonify({"message": f"Varredura FNET dos últimos {dias} dias iniciada.", "task_id": tarefa}), 202
    if action == "buscar_gerencial_historico_fii":
        try:
            dias = max(1, min(int(periodo or 30), 30))
        except (TypeError, ValueError):
            return jsonify({"message": "Informe um período entre 1 e 30 dias."}), 400
        tarefa = _registrar_tarefa(action, f"Relatórios gerenciais históricos de FIIs — últimos {dias} dias")
        _executar_em_background(tarefa, _buscar_relatorio_gerencial_historico_fii, dias)
        return jsonify({"message": f"Busca histórica de relatórios gerenciais de FIIs dos últimos {dias} dias iniciada.", "task_id": tarefa}), 202
    if action == "processar_pendentes_acao":
        if not ticker:
            return jsonify({"message": "Informe o ticker da ação para processar somente seus pendentes."}), 400
        from services import orquestrador
        tarefa = _registrar_tarefa(action, f"Classificação de pendentes de {ticker}", ticker)
        _executar_em_background(tarefa, orquestrador.processar_ia_acoes, ticker)
        return jsonify({"message": f"Classificação dos documentos PENDENTE_ACAO de {ticker} iniciada.", "task_id": tarefa}), 202
    if action == "processar_pendentes_fii":
        if not ticker:
            return jsonify({"message": "Informe o ticker do FII para processar somente seus pendentes."}), 400
        from atualizador_documentos import rotina_processar_pendentes
        tarefa = _registrar_tarefa(action, f"Classificação de pendentes FII de {ticker}", ticker)
        _executar_em_background(tarefa, rotina_processar_pendentes, None, ticker)
        return jsonify({"message": f"Classificação dos documentos PENDENTE de {ticker} iniciada.", "task_id": tarefa}), 202
    if action == "organizar_documento_drive":
        try:
            documento_id = int(documento_id)
            if documento_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"message": "Documento inválido."}), 400
        from atualizador_documentos import rotina_processar_acoes, rotina_processar_pendentes
        from pipeline_dados.banco_dados import DocumentosQualitativos
        from atualizador_documentos import SessionDB
        session = SessionDB()
        try:
            documento = session.query(DocumentosQualitativos).filter_by(id=documento_id).first()
            if not documento:
                return jsonify({"message": "Documento não encontrado."}), 404
            status_documento = documento.status_processamento
            alvo = documento.ativo.ticker
        finally:
            session.close()
        if status_documento == "AGUARDANDO_REVISAO":
            # "Salvar no Drive" na revisão = aceitar o tipo oficial atual
            # e organizar (mesmo confirmar_classificacao_manual do botão
            # Classificar, sem trocar o tipo). Tipo fora do catálogo
            # oficial não é aceito às cegas: exige Classificar.
            from atualizador_documentos import confirmar_classificacao_manual
            from config import TIPOS_DOC_ACAO, TIPOS_DOC_FII
            session = SessionDB()
            try:
                documento = session.query(DocumentosQualitativos).filter_by(id=documento_id).first()
                if not documento:
                    return jsonify({"message": "Documento não encontrado."}), 404
                if documento.status_processamento != "AGUARDANDO_REVISAO":
                    return jsonify({"message": f"Este documento já saiu da revisão ({documento.status_processamento}); nada foi alterado."}), 409
                tipo_ativo = str(getattr(documento.ativo.tipo, "value", documento.ativo.tipo)).upper()
                tipos_permitidos = set((TIPOS_DOC_ACAO if tipo_ativo == "ACAO" else TIPOS_DOC_FII).values())
                tipo_atual = documento.tipo_documento
                if tipo_atual not in tipos_permitidos:
                    return jsonify({"message": f"O tipo atual ('{tipo_atual}') não está no catálogo oficial; use Classificar para escolher o tipo."}), 409
                link = confirmar_classificacao_manual(documento, tipo_atual)
                if not link:
                    raise RuntimeError("arquivo_nao_organizado_no_drive")
                session.commit()
                return jsonify({"message": f"Documento de {alvo} salvo no Drive como '{tipo_atual}'."})
            except Exception:
                session.rollback()
                return jsonify({"message": "Não foi possível organizar o PDF no Drive; o documento continua aguardando revisão."}), 502
            finally:
                session.close()
        if status_documento == "PENDENTE":
            tarefa = _registrar_tarefa(action, f"Organização no Drive: {alvo}", alvo)
            _executar_em_background(tarefa, rotina_processar_pendentes, documento_id)
        elif status_documento == "PENDENTE_ACAO":
            tarefa = _registrar_tarefa(action, f"Organização no Drive: {alvo}", alvo)
            _executar_em_background(tarefa, rotina_processar_acoes, alvo, documento_id)
        else:
            return jsonify({"message": f"Este documento está em {status_documento} e não pode ser reenviado pela fila pendente."}), 409
        return jsonify({"message": f"Documento de {alvo} enviado para classificação e organização no Drive.", "task_id": tarefa}), 202
    if action == "corrigir_tipo_documento":
        try:
            documento_id = int(documento_id)
            if documento_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"message": "Documento inválido."}), 400
        novo_tipo = " ".join(str(dados.get("tipo_documento") or "").split()).strip()
        if not 3 <= len(novo_tipo) <= 120:
            return jsonify({"message": "Escolha um tipo de documento válido."}), 400
        from atualizador_documentos import SessionDB, confirmar_classificacao_manual
        from pipeline_dados.banco_dados import DocumentosQualitativos
        session = SessionDB()
        try:
            documento = session.query(DocumentosQualitativos).filter_by(id=documento_id).first()
            if not documento:
                return jsonify({"message": "Documento não encontrado."}), 404
            from config import TIPOS_DOC_ACAO, TIPOS_DOC_FII
            tipo_ativo = str(getattr(documento.ativo.tipo, "value", documento.ativo.tipo)).upper()
            tipos_permitidos = set((TIPOS_DOC_ACAO if tipo_ativo == "ACAO" else TIPOS_DOC_FII).values())
            if novo_tipo not in tipos_permitidos:
                return jsonify({"message": "Tipo não pertence ao catálogo oficial deste ativo."}), 400
            anterior = documento.tipo_documento
            link = confirmar_classificacao_manual(documento, novo_tipo)
            if not link:
                raise RuntimeError("arquivo_nao_organizado_no_drive")
            session.commit()
            mensagem = f"Tipo alterado de '{anterior}' para '{novo_tipo}' e arquivo organizado no Drive."
            return jsonify({"message": mensagem, "drive_renamed": True})
        except Exception as exc:
            session.rollback()
            return jsonify({"message": "Não foi possível organizar o PDF no Drive; o tipo não foi alterado. Tente 'Salvar no Drive' ou consulte a origem do documento."}), 502
        finally:
            session.close()

    if action == "responder_classificacao_fii":
        # Decisão da pergunta de classificação pela Central: mesma lógica
        # do botão do Telegram (responder_pergunta_classificacao revalida
        # o estado; pergunta já respondida/encerrada não é sobrescrita).
        from services.pergunta_classificacao_fii import (
            OPCOES_CLASSIFICACAO,
            encerrar_mensagem_pergunta,
            listar_perguntas_pendentes,
            responder_pergunta_classificacao,
        )
        try:
            pergunta_id = int(dados.get("pergunta_id"))
            if pergunta_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"message": "Pergunta inválida."}), 400
        opcao = str(dados.get("opcao") or "").strip().lower()
        if opcao not in OPCOES_CLASSIFICACAO:
            return jsonify({"message": "Escolha Papel, Tijolo, Híbrido ou FOF."}), 400
        # Captura a mensagem do Telegram antes de responder para poder
        # encerrá-la depois (best-effort; falha não desfaz a decisão).
        mensagem_telegram = next(
            (item for item in listar_perguntas_pendentes()
             if item["id"] == pergunta_id),
            None,
        )
        try:
            resultado = responder_pergunta_classificacao(pergunta_id, opcao)
        except Exception:
            logger.exception("Falha ao responder classificação pela Central")
            return jsonify({"message": "Não foi possível gravar a classificação. A pergunta continua pendente; tente de novo."}), 502
        status_resultado = resultado.get("status")
        if status_resultado == "nao_encontrada":
            return jsonify({"message": "Pergunta não encontrada."}), 404
        if mensagem_telegram:
            if status_resultado == "respondida":
                texto = (
                    f"✅ {resultado['ticker']} classificado como "
                    f"{resultado['tipo']} / {resultado['segmento']} "
                    "pela Central de Controle.\n"
                    "Decisão manual bloqueada e BD_FIIs atualizada."
                )
            elif status_resultado == "encerrada_outra_via":
                texto = (
                    f"ℹ️ {resultado.get('ticker', 'Este FII')} já foi "
                    "classificado por outra via. Pergunta encerrada sem "
                    "alterar a classificação."
                )
            else:
                texto = "ℹ️ Esta pergunta já foi encerrada."
            encerrar_mensagem_pergunta(
                mensagem_telegram.get("chat_id"),
                mensagem_telegram.get("message_id"),
                texto,
            )
        if status_resultado == "respondida":
            mensagem = (
                f"{resultado['ticker']} classificado como "
                f"{resultado['tipo']} / {resultado['segmento']}."
            )
        elif status_resultado == "encerrada_outra_via":
            mensagem = (
                f"{resultado.get('ticker', 'O FII')} já estava classificado "
                f"({resultado.get('tipo') or 'N/D'} / "
                f"{resultado.get('segmento') or 'N/D'}); nada foi alterado."
            )
        else:
            mensagem = "Esta pergunta já foi encerrada; nada foi alterado."
        return jsonify({"message": mensagem, "resultado": status_resultado})
    if action in ("aprovar_cadastro", "rejeitar_cadastro"):
        # Mesma decisão do cartão do Telegram: só solicitação ainda
        # pendente, revalidada na gravação (origens_permitidas), clique
        # repetido idempotente, favoritos aplicados/descartados e
        # solicitante avisado só quando houve mudança real.
        from pipeline_dados.modelos_usuarios import (
            STATUS_APROVADO,
            STATUS_PENDENTE,
            STATUS_REJEITADO,
        )
        from pipeline_dados.repositorio_usuarios import RepositorioUsuarios
        try:
            usuario_id = int(dados.get("usuario_id"))
            if usuario_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"message": "Solicitação inválida."}), 400
        aprovar = action == "aprovar_cadastro"
        alvo = STATUS_APROVADO if aprovar else STATUS_REJEITADO
        rotulo = "aprovado" if aprovar else "rejeitado"
        repositorio = RepositorioUsuarios()
        try:
            decidir = repositorio.aprovar if aprovar else repositorio.rejeitar
            dto, mudou = decidir(
                usuario_id, origens_permitidas={STATUS_PENDENTE})
        except Exception:
            logger.exception("Falha ao decidir cadastro pela Central")
            return jsonify({"message": "Não foi possível gravar a decisão agora. A solicitação continua como está; tente de novo."}), 502
        if dto is None:
            return jsonify({"message": "Solicitação não encontrada."}), 404
        if not mudou and dto.status != alvo:
            return jsonify({
                "message": (
                    "Esta solicitação já não está pendente "
                    f"(situação atual: {dto.status}); nada foi alterado."
                ),
            }), 409
        try:
            from bot import cadastro as cadastro_bot
            if dto.status == STATUS_APROVADO:
                cadastro_bot.aplicar_favoritos_pendentes(usuario_id)
            else:
                cadastro_bot.descartar_favoritos_pendentes(usuario_id)
            if mudou:
                cadastro_bot.notificar_usuario(dto)
        except Exception:
            # A decisão já está gravada; favoritos/aviso são best-effort
            # aqui (mesmo espírito do fluxo do Telegram, que também não
            # desfaz a decisão se o aviso falhar).
            logger.exception(
                "Decisão de cadastro gravada, mas favoritos/aviso falharam")
        nome = dto.nome or "Solicitante"
        mensagem = (
            f"{nome} {rotulo}." if mudou
            else f"{nome} já constava como {rotulo}."
        )
        return jsonify({"message": mensagem, "mudou": bool(mudou)})

    from services import orquestrador
    acoes = {
        "forcar_docs_acoes": ("Coleta de PDFs de ações", orquestrador.coleta_docs_acoes),
        "forcar_cvm": ("Atualização CVM/ITR", orquestrador.varredura_diaria),
        "forcar_fiis": ("Coleta de informes de FIIs", orquestrador.coleta_informes_fiis),
        "processar_acoes_ia": ("Classificação de ações com IA", orquestrador.processar_ia_acoes),
        "alimentar_ia": ("Alimentação da base de IA", orquestrador.alimentar_ia),
        "auditar_drive": ("Auditoria do Google Drive", orquestrador.auditar_drive),
    }
    if action == "gerar_resumos_ia":
        from services.resumos_ativos import gerar_resumos_ativos
        acoes[action] = ("Geração de resumos por IA", gerar_resumos_ativos)
    if action == "diagnostico_fontes":
        acoes[action] = ("Diagnóstico das fontes", _diagnostico_fontes)
    if action == "corrigir_taxonomia_fiis":
        from services.taxonomia_fiis_automatica import corrigir_taxonomia_fiis
        acoes[action] = ("Correção automática da taxonomia de FIIs", corrigir_taxonomia_fiis)
    if action not in acoes:
        return jsonify({"message": "Comando não disponível na Central."}), 400
    descricao, funcao = acoes[action]
    tarefa = _registrar_tarefa(action, descricao)
    _executar_em_background(tarefa, funcao)
    return jsonify({"message": f"{descricao} iniciado em segundo plano.", "task_id": tarefa}), 202

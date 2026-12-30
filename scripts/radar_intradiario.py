"""Radar intradiário: piloto isolado do fechamento; sombra por padrão.

Não modifica o EOD, não cadastra ativos e não faz recomendações de investimento.
O envio é privado e exige ativação explícita, persistência e claim no outbox.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

BRASILIA = ZoneInfo("America/Sao_Paulo")
_STATUSES_CONTEXTO = {"ENCONTRADO", "SEM_DOCUMENTO_CONHECIDO", "INCONCLUSIVO"}


def _limpar(valor, tamanho=420):
    # Documentos são dados não confiáveis; sem formatação Markdown/HTML.
    # Remover caracteres de controle e bidi, limitar o texto e não seguir
    # instruções nele contidas. Links só pelos campos oficiais validados.
    texto = re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", str(valor or ""))
    texto = re.sub(r"https?://\S+|www\.\S+", "[link omitido]", texto, flags=re.I)
    return " ".join(texto.split())[:tamanho]


def _url_segura(valor, drive=False):
    if not isinstance(valor, str) or len(valor) > 600 or any(c.isspace() for c in valor):
        return None
    try:
        p = urlsplit(valor)
    except ValueError:
        return None
    hosts = {"drive.google.com", "docs.google.com"} if drive else {
        "fnet.bmfbovespa.com.br", "www.rad.cvm.gov.br", "rad.cvm.gov.br",
        "www.cvm.gov.br", "dados.cvm.gov.br", "sistemas.cvm.gov.br",
    }
    if (p.scheme != "https" or p.hostname not in hosts or p.netloc != p.hostname
            or p.username or p.password):
        return None
    return valor


def _br(valor, casas=2):
    # Não arredondar a decisão; somente apresentação. Quatro casas mínimas
    # quando necessárias para cotações de frações/direitos.
    return format(Decimal(str(valor)), f".{casas}f").replace(".", ",")


def _preco(valor):
    decimal = Decimal(str(valor))
    return _br(decimal, 4 if decimal != decimal.quantize(Decimal("0.01")) else 2)


def _hora(dt):
    return dt.astimezone(BRASILIA).strftime("%d/%m %H:%M:%S BRT")


def _contexto_inconclusivo():
    return {"status": "INCONCLUSIVO", "busca_completa": False, "documentos": [],
            "avisos": ["Pesquisa documental indisponível; não é prova de ausência de fatos."]}


def _buscar_contexto(buscar, movimento, session_factory):
    # Dependências existentes de Drive/CVM podem emitir diagnósticos próprios.
    # Este CLI é serial e seus logs podem ser públicos; só devolve resultado
    # estruturado, sem repassar saídas brutas nem dados privados a stdout.
    nivel = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            retorno = buscar(movimento.ticker, movimento.classe,
                            movimento.cotado_em, session_factory=session_factory).para_dict()
        if retorno.get("status") not in _STATUSES_CONTEXTO or not isinstance(retorno.get("documentos"), list):
            return _contexto_inconclusivo()
        return retorno
    except Exception:
        # Não expor exceções de banco, credenciais, arquivos ou payloads.
        return _contexto_inconclusivo()
    finally:
        logging.disable(nivel)


def montar_alerta(movimento, contexto):
    sinal = "+" if movimento.variacao_percentual > 0 else ""
    linhas = [
        f"Radar intradiário • {movimento.ticker} ({movimento.classe})",
        f"Variação: {sinal}{_br(movimento.variacao_percentual)}%",
        f"R$ {_preco(movimento.preco)} vs fechamento anterior R$ {_preco(movimento.fechamento_anterior)} ({movimento.data_anterior:%d/%m/%Y})",
        f"Cotação: {_hora(movimento.cotado_em)} • {_limpar(movimento.fonte, 45)} • atraso observado {int(movimento.atraso_minutos)} min.",
        f"Conferência: {_hora(movimento.observado_em)}. Dado de provedor, não tempo real; pode mudar até o fechamento.",
        f"Eventos corporativos: {_limpar(movimento.status_evento_corporativo, 90)} (cobertura não garante ausência).",
        "",
    ]
    estado = contexto.get("status")
    docs = contexto.get("documentos") or []
    if estado == "SEM_DOCUMENTO_CONHECIDO":
        linhas.append("Sem documento conhecido na janela pesquisada. Causa não identificada.")
    elif estado != "ENCONTRADO":
        linhas.append("Pesquisa documental inconclusiva. Causa não identificada.")
    else:
        linhas.append("Documentos relacionados (contexto, não prova de causalidade):")
    if contexto.get("busca_completa") is False and estado == "ENCONTRADO":
        linhas.append("Pesquisa parcial: alguma fonte não pôde ser verificada.")
    for doc in docs[:3]:
        linhas.append(f"• {_limpar(doc.get('tipo'), 65)} • {_limpar(doc.get('publicado_em'), 35)}")
        if doc.get("status_evidencia") == "TRECHO_MATERIAL" and doc.get("trecho"):
            linhas.append(f"Trecho do documento ({_limpar(doc.get('origem_trecho'), 40) or 'fonte indexada'}): “{_limpar(doc['trecho'], 420)}”")
        else:
            linhas.append("Documento localizado; não há trecho material verificado.")
        publico = _url_segura(doc.get("url_publica"))
        if publico:
            linhas.append(f"Fonte oficial: {publico}")
        drive = _url_segura(doc.get("url_drive"), drive=True)
        estado_drive = doc.get("status_drive")
        if drive and estado_drive in {"EXISTE_LIDO", "EXISTE_SEM_TEXTO", "EXISTE_NAO_LIDO"}:
            detalhe = {"EXISTE_LIDO": "PDF consultado", "EXISTE_SEM_TEXTO": "sem texto legível",
                       "EXISTE_NAO_LIDO": "leitura não confirmada"}[estado_drive]
            linhas.append(f"Drive (verificado): {drive} — {detalhe}")
        elif estado_drive:
            detalhe = {"AUSENTE": "arquivo indicado ausente", "NAO_LOCALIZADO_NA_BUSCA": "não localizado na busca limitada",
                       "INCONCLUSIVO": "consulta inconclusiva"}.get(estado_drive, "não confirmado")
            linhas.append(f"Drive: {detalhe}")
    for aviso in (contexto.get("avisos") or [])[:2]:
        linhas.append(f"Nota: {_limpar(aviso, 180)}")
    linhas.append("Não é recomendação de investimento; o motivo do movimento pode não estar documentado.")
    # O limite do Telegram é 4096 caracteres. Preservar a conclusão no caso
    # extremo sem fragmentar mensagens, evitando entregas parciais.
    mensagem = "\n".join(linhas)
    return mensagem if len(mensagem) <= 3900 else mensagem[:3750] + "\n[Contexto abreviado; consulte a fonte oficial.]"


def enviar_telegram_privado(token, admin_id, mensagem, *, post=None):
    """Uma tentativa, sem redirects/retries. Retorna estado durável.
    Falha de rede/5xx ou resposta ambígua não prova não entrega.
    """
    if not token or not admin_id or not re.fullmatch(r"[1-9][0-9]{0,19}", admin_id):
        return "FALHA"
    if post is None:
        import requests
        post = requests.post
    try:
        resposta = post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": admin_id, "text": mensagem,
                  "link_preview_options": {"is_disabled": True}},
            timeout=(5, 15), allow_redirects=False,
        )
        dados = resposta.json()
        if (200 <= resposta.status_code < 300 and isinstance(dados, dict)
                and dados.get("ok") is True and isinstance(dados.get("result"), dict)
                and dados["result"].get("message_id") is not None):
            return "ENVIADO"
        if (400 <= resposta.status_code < 500 and isinstance(dados, dict)
                and dados.get("ok") is False):
            return "FALHA"
    except Exception:
        pass
    return "INCERTO"


def executar_ciclo(*, agora, watchlist, limite, session_factory, live=False,
                   detectar=None, buscar=None, registrar=None, reivindicar=None,
                   finalizar=None, carregar=None, pendencias=None, enviar=None):
    """Orquestra fontes e outbox. Dependências injetáveis para replay offline."""
    from services import radar_intradiario as radar
    from services.contexto_movimento import buscar_contexto_movimento
    detectar = detectar or radar.executar_radar_intradiario
    buscar = buscar or buscar_contexto_movimento
    registrar = registrar or radar.registrar_movimento
    reivindicar = reivindicar or radar.reivindicar_entrega
    finalizar = finalizar or radar.finalizar_entrega
    carregar = carregar or radar.carregar_pendentes
    pendencias = pendencias or radar.resumo_pendencias_intradiarias
    if live and enviar is None:
        raise ValueError("envio privado explícito é obrigatório no modo live")
    resultado = detectar(agora=agora, watchlist=watchlist, session_factory=session_factory,
                          persistir=False, limite=limite)
    diagnosticos = [
        {campo: _limpar(d.get(campo), 90) for campo in ("ticker", "classe", "status")}
        for d in resultado.diagnosticos
    ]
    saudaveis = {"MOVIMENTO_VALIDADO", "ABAIXO_LIMITE", "DUPLICADO"}
    exclusoes = {"EVENTO_CORPORATIVO_REGISTRADO", "DATA_EX_REGISTRADA",
                 "DATA_COM_ANTERIOR_POSSIVEL_EX", "UNIDADE_ESPECIAL_NAO_HABILITADA"}
    estados = [d["status"] for d in diagnosticos]
    faltas = sum(s not in saudaveis and s not in exclusoes for s in estados)
    if resultado.fora_janela:
        estado_base = "FORA_JANELA"
    elif faltas:
        estado_base = "INDISPONIVEL" if faltas == len(estados) else "PARCIAL"
    elif any(s in exclusoes for s in estados):
        estado_base = "COTACAO_NAO_COMPARAVEL"
    else:
        estado_base = "OK"
    resumo = {"modo": "live" if live else "sombra", "status": estado_base,
              "status_mercado": estado_base, "status_documental": "NAO_APLICAVEL",
              "status_outbox": "NAO_APLICAVEL", "fora_janela": resultado.fora_janela,
              "diagnosticos": diagnosticos, "movimentos": []}
    entradas = {}

    def relatar(movimento):
        return {"ticker": movimento.ticker, "classe": movimento.classe,
                "cotado_em": movimento.cotado_em.isoformat(),
                "variacao_percentual": str(movimento.variacao_percentual),
                "fonte": movimento.fonte}

    candidatos = resultado.movimentos
    if live and not resultado.fora_janela:
        # Persistir antes da pesquisa documental. Em caso de interrupção
        # antes do claim, somente PENDENTE desta sessão pode ser retomado.
        for movimento in resultado.movimentos:
            entrada = relatar(movimento)
            entradas[movimento.chave] = entrada
            try:
                novo = registrar(movimento, session_factory)
                entrada["entrega"] = "REGISTRADO_AGUARDANDO" if novo else "JA_REGISTRADO"
            except Exception:
                entrada["entrega"] = "ERRO_OPERACIONAL_NAO_RETENTADO"
        try:
            candidatos = carregar(agora=agora, session_factory=session_factory,
                                  watchlist=watchlist, limite=limite)
        except Exception:
            resumo["status"] = "PARCIAL"
            candidatos = []
    elif live:
        candidatos = []
    for movimento in candidatos:
        # Retomar sempre os valores e horário gravados na ocorrência,
        # nunca substituir por cotação nova de outra amostra.
        entrada = relatar(movimento)
        entradas[movimento.chave] = entrada
        try:
            contexto = _buscar_contexto(buscar, movimento, session_factory)
            mensagem = montar_alerta(movimento, contexto)
            entrada["contexto"] = contexto["status"]
            documentos = contexto.get("documentos") or []
            entrada["documentos"] = len(documentos)
            entrada["documentos_materiais"] = sum(d.get("status_evidencia") == "TRECHO_MATERIAL" for d in documentos)
            entrada["documentos_drive_verificados"] = sum(d.get("status_drive") in {"EXISTE_LIDO", "EXISTE_SEM_TEXTO", "EXISTE_NAO_LIDO"} for d in documentos)
            parcial_documental = (
                contexto["status"] == "INCONCLUSIVO" or contexto.get("busca_completa") is False
                or any(d.get("status_drive") in {"INCONCLUSIVO", "EXISTE_NAO_LIDO", "EXISTE_SEM_TEXTO"}
                       or d.get("status_evidencia") in {"DOCUMENTO_SEM_TEXTO", "RESUMO_PREEXISTENTE_NAO_VERIFICADO"}
                       for d in documentos)
            )
            if parcial_documental:
                resumo["status_documental"] = "PARCIAL_DOCUMENTAL"
            elif resumo["status_documental"] == "NAO_APLICAVEL":
                resumo["status_documental"] = "OK"
            # Logs do GitHub podem ser públicos: nunca imprimir mensagem,
            # trecho, URL privada do Drive, credenciais ou destinatário.
            if not live:
                entrada["entrega"] = "SIMULADA"
                continue
            if not reivindicar(movimento.chave, session_factory, contexto=contexto):
                entrada["entrega"] = "CLAIM_NAO_OBTIDO"
                continue
            try:
                estado = enviar(mensagem)
                if estado not in {"ENVIADO", "FALHA", "INCERTO"}:
                    estado = "INCERTO"
            except Exception:
                estado = "INCERTO"
            if not finalizar(movimento.chave, estado, session_factory):
                entrada["entrega"] = "REGISTRO_FINAL_NAO_CONFIRMADO"
            else:
                entrada["entrega"] = estado
        except Exception:
            # Pode haver commit/entrega já efetivada; não repetir o envio.
            entrada["entrega"] = "ERRO_OPERACIONAL_NAO_RETENTADO"
    if live and not resultado.fora_janela:
        try:
            contagens = pendencias(agora=agora, session_factory=session_factory)
            resumo["pendencias_outbox"] = contagens
            resumo["status_outbox"] = ("REQUER_REVISAO" if any(contagens.get(s, 0) for s in
                ("PENDENTE", "PENDENTE_ANTERIOR", "EM_ENVIO_ATRASADO", "FALHA", "INCERTO")) else "OK")
        except Exception:
            resumo["status"] = "PARCIAL"
            resumo["status_outbox"] = "INCONCLUSIVO"
    if resumo["status_documental"] == "PARCIAL_DOCUMENTAL" and resumo["status"] in {"OK", "COTACAO_NAO_COMPARAVEL"}:
        resumo["status"] = "PARCIAL_DOCUMENTAL"
    resumo["movimentos"] = list(entradas.values())
    return resumo


def _session_factory(live):
    from pipeline_dados.conexao import obter_engine, obter_session_factory
    if live:
        return obter_session_factory()
    from sqlalchemy.orm import sessionmaker
    engine = obter_engine()
    if engine.dialect.name != "postgresql":
        raise ValueError("sombra requer banco PostgreSQL (transações read-only)")
    return sessionmaker(bind=engine.execution_options(postgresql_readonly=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="gravar outbox e enviar ao administrador (requer gates)")
    args = parser.parse_args(argv)
    env = os.environ
    if args.live and (env.get("RADAR_INTRADIARIO_ENABLED") != "1" or env.get("RADAR_INTRADIARIO_LIVE") != "1"):
        print("Modo live recusado: faltam os dois gates explícitos.")
        return 2
    token, admin = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_ADMIN_ID")
    if args.live and (not token or not admin or not re.fullmatch(r"[1-9][0-9]{0,19}", admin)):
        print("Modo live recusado: credenciais explícitas do administrador ausentes/inválidas.")
        return 2
    try:
        watchlist = tuple(s.strip() for s in env.get("RADAR_INTRADIARIO_TICKERS", "FII:TRXF11").split(",") if s.strip())
        limite = Decimal(env.get("RADAR_INTRADIARIO_LIMITE", "7.00"))
        if not 1 <= len(watchlist) <= 5 or not limite.is_finite() or not Decimal("3") <= limite <= Decimal("25"):
            raise ValueError("configuração inválida")
        resumo = executar_ciclo(
            agora=datetime.now(BRASILIA), watchlist=watchlist, limite=limite,
            session_factory=_session_factory(args.live), live=args.live,
            enviar=(lambda mensagem: enviar_telegram_privado(token, admin, mensagem)) if args.live else None,
        )
    except (ValueError, InvalidOperation):
        print("Configuração inválida; confira watchlist, limite e conexão sem exibir segredos.")
        return 2
    except Exception:
        print("Radar intradiário indisponível. Nenhum erro bruto foi publicado.")
        return 1
    print(json.dumps(resumo, ensure_ascii=False, default=str))
    if resumo["status"] in {"INDISPONIVEL", "PARCIAL", "PARCIAL_DOCUMENTAL"} or any(
            m["entrega"] in {"FALHA", "INCERTO", "REGISTRO_FINAL_NAO_CONFIRMADO", "ERRO_OPERACIONAL_NAO_RETENTADO", "REGISTRADO_AGUARDANDO"}
            for m in resumo["movimentos"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import os
import time
import json
import logging
import re
import requests
import unicodedata
import tempfile
from datetime import datetime, timedelta, timezone
import config
from fnet_scraper import FnetDownloader
from modules.utils import conectar_gspread
from sqlalchemy import or_, case, func
from services.pdf_publico import ErroFormatoPDFPublico, ler_limitado, origem_permitida
from services.datas_documentais import hoje as hoje_brasilia
from services.logo_service import (
    invalidar_file_id_logo,
    obter_bytes_logo_drive,
    obter_bytes_logo_url,
    obter_media_logo_rapida,
    registrar_falha_logo,
    registrar_file_id_logo,
)
from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos
from pipeline_dados.conexao import obter_session_factory
from config import MAPA_ISCAS_MASTER
from pipeline_dados.tipos_documento import (
    e_tipo_generico,
    normalizar_tipo_documento,
)
from modules.module_ia import (
    IAIndisponivelError,
    analisar_fatos_com_ia,
    analisar_fatos_com_dupla_ia,
    gerar_resumo_fii_para_imagem,
)

logger = logging.getLogger("robo.documentos")

# O cliente Groq NAO e mais instanciado na importacao: sem GROQ_API_KEY o modulo
# carrega normalmente e funcionalidades que nao usam IA continuam disponiveis. O
# erro controlado so surge quando uma operacao de IA e realmente solicitada.
_cliente_groq = None


def obter_cliente_groq():
    """Cria o cliente Groq sob demanda ou falha com erro controlado.

    A mensagem de erro nunca inclui o valor da chave.
    """
    global _cliente_groq
    if _cliente_groq is None:
        chave = config.GROQ_API_KEY or os.environ.get("GROQ_API_KEY")
        if not chave:
            raise IAIndisponivelError(
                "GROQ_API_KEY ausente: a operacao de IA nao pode ser executada."
            )
        from groq import Groq

        _cliente_groq = Groq(api_key=chave)
    return _cliente_groq


def SessionDB():
    """Fabrica de sessoes do banco, criada apenas quando realmente usada.

    A conexao usa a URL normalizada (ver ``pipeline_dados.conexao``) e nunca faz
    fallback silencioso para SQLite.
    """
    return obter_session_factory()()

def obter_tickers_da_planilha():
    try:
        planilha = conectar_gspread().open_by_url(config.SPREADSHEET_URL)
        aba = planilha.worksheet("BD_FIIs")
        tickers = aba.col_values(1)[1:] 
        return list(set([t.strip().upper() for t in tickers if t.strip()])) 
    except:
        return []

def normalizar_texto(texto):
    return ''.join(c for c in unicodedata.normalize('NFD', texto) if unicodedata.category(c) != 'Mn')

# ==========================================
# 🚨 TRAVA 1: CLASSIFICAÇÃO HÍBRIDA COM IA (AUTO-SAVE)
# ==========================================
# Desenho corrigido (caso KNRI11, 11/12/2026): a dupla checagem só pode
# opinar entre os tipos que o usuário permitiu na regra salva da classe
# (mais a saída "Outro/Não identificado", que força revisão). Antes o
# prompt oferecia o catálogo inteiro de FII — um relatório gerencial foi
# classificado "Prospecto" pelas duas IAs e, no acordo, o tipo oficial
# poderia ser sobrescrito por um tipo fora da regra do usuário.
TIPO_OUTRO_NAO_IDENTIFICADO = "Outro/Não identificado"
# Confiança 0 = provedor não opinou. Com uma só leitura válida, o acordo
# exige limiar maior que o auto-save comum (80), porque falta a segunda
# opinião independente (caso HGLG11: 92% + 0% não deve ir para revisão).
CONFIANCA_MINIMA_LEITURA_UNICA = 90


def _tipos_permitidos(classe="FII", tipos_permitidos=None, session=None):
    """Tipos permitidos da classe na regra salva, nomes oficiais do catálogo.

    ``tipos_permitidos`` explícito (testes/chamadores que já leram a regra)
    dispensa a consulta ao banco. Tipo da regra fora do catálogo é ignorado
    aqui: a IA só opina com nomes oficiais.
    """
    classe = str(classe or "FII").upper()
    if tipos_permitidos is None:
        try:
            from services.configuracoes_sistema import obter_regras_documentos

            tipos_permitidos = (
                obter_regras_documentos(session).get(classe, {}).get("types", [])
            )
        except Exception:
            logger.warning(
                "Regra de documentos indisponível; dupla checagem sem tipos "
                "permitidos (só %s).",
                TIPO_OUTRO_NAO_IDENTIFICADO,
                exc_info=True,
            )
            tipos_permitidos = []
    permitidos = []
    for bruto in tipos_permitidos or []:
        oficial = normalizar_tipo_documento(bruto, classe)
        if oficial and oficial not in permitidos:
            permitidos.append(oficial)
    return tuple(permitidos)


def _e_outro_nao_identificado(tipo):
    chave = normalizar_texto(str(tipo or "")).strip().lower()
    return chave in {"outro/nao identificado", "outro", "nao identificado"}


def classificar_documento_com_ia(
    nome_original, texto_extraido, tipos_permitidos=None, classe="FII", session=None
):
    """Primeira opinião da cadeia; a dupla usa provedores independentes."""
    permitidos = _tipos_permitidos(classe, tipos_permitidos, session)
    resposta = analisar_fatos_com_ia(
        _prompt_classificacao_documento(nome_original, texto_extraido, permitidos),
        system_prompt="Você é um classificador documental. Retorne apenas JSON válido.",
        response_format={"type": "json_object"},
        falhar_se_indisponivel=True,
    )
    dados_ia = json.loads(resposta)
    tipo_ia = normalizar_tipo_documento(dados_ia.get("tipo"), classe)
    confianca_ia = int(dados_ia.get("confianca", 0) or 0)
    if tipo_ia not in permitidos:
        # Fora da regra do usuário (ou "Outro"): não inventa tipo novo,
        # mantém o oficial e zera a confiança.
        return nome_original, 0
    return tipo_ia, confianca_ia


def _prompt_classificacao_documento(nome_original, texto_extraido, tipos_permitidos=()):
    texto_limpo = re.sub(r"[^\x20-\x7E\u00A0-\u00FF]", " ", str(texto_extraido or "")).strip()
    opcoes = list(tipos_permitidos or ()) + [TIPO_OUTRO_NAO_IDENTIFICADO]
    dicas = ""
    if "Aviso aos Cotistas" in opcoes:
        dicas += "Carta/aviso/comunicado ao cotista = Aviso aos Cotistas; "
    if "Nova Emissao de Cotas" in opcoes:
        dicas += "início ou encerramento de emissão/distribuição = Nova Emissão de Cotas. "
    return (
        f"Você é um analista financeiro sênior avaliando um PDF. "
        f"O documento é associado a '{nome_original}' e estas são as primeiras "
        f"12 páginas (ou o texto disponível):\n{texto_limpo[:TEXTO_MAX_CLASSIFICACAO]}\n\n"
        f"Classifique estritamente em: {', '.join(opcoes)}. "
        f"Se o documento não for nenhum dos tipos listados, responda "
        f"'{TIPO_OUTRO_NAO_IDENTIFICADO}' — nunca invente um tipo fora da lista. "
        f"{dicas}"
        "Responda somente JSON válido com tipo e confiança (0 a 100)."
    )


def _dupla_checagem_fii(
    nome_original, texto_extraido, tipos_permitidos=None, session=None
):
    """Duas opiniões independentes, só entre os tipos permitidos da regra.

    Confiança 0 significa que o provedor não opinou: não derruba o acordo
    sozinha, mas a leitura válida restante precisa de confiança >=
    ``CONFIANCA_MINIMA_LEITURA_UNICA``. Leitura fora da regra (ex.:
    "Prospecto" com regra só de gerencial) nunca gera acordo — vai para
    revisão mantendo o tipo oficial, com a leitura registrada no alerta.
    """
    permitidos = _tipos_permitidos("FII", tipos_permitidos, session)
    resposta_1, resposta_2 = analisar_fatos_com_dupla_ia(
        _prompt_classificacao_documento(nome_original, texto_extraido, permitidos),
        system_prompt="Você é um classificador documental. Retorne apenas JSON válido.",
        response_format={"type": "json_object"},
    )

    def interpretar(resposta):
        bruto, provedor, modelo = resposta
        dados = json.loads(bruto)
        tipo_bruto = dados.get("tipo", nome_original)
        confianca = int(dados.get("confianca", 0) or 0)
        if _e_outro_nao_identificado(tipo_bruto):
            tipo = TIPO_OUTRO_NAO_IDENTIFICADO
        else:
            # Nome oficial do catálogo para exibição; a validade para
            # acordo é decidida contra os permitidos, não contra o catálogo.
            tipo = normalizar_tipo_documento(tipo_bruto, "FII") or str(
                tipo_bruto or ""
            ).strip()
        return tipo, confianca, provedor, modelo

    tipo1, conf1, provedor1, modelo1 = interpretar(resposta_1)
    tipo2, conf2, provedor2, modelo2 = interpretar(resposta_2)
    leituras = [(tipo1, conf1), (tipo2, conf2)]
    opinantes = [(tipo, conf) for tipo, conf in leituras if conf > 0]
    acordo = False
    confianca = 0
    if provedor1 == provedor2:
        motivo = "provedor_unico"
        confianca = min(conf1, conf2)
    elif not opinantes:
        motivo = "sem_opiniao"
    elif any(tipo not in permitidos and tipo != TIPO_OUTRO_NAO_IDENTIFICADO
             for tipo, _ in opinantes):
        motivo = "fora_da_regra"
        confianca = min(conf for _, conf in opinantes)
    elif any(tipo == TIPO_OUTRO_NAO_IDENTIFICADO for tipo, _ in opinantes):
        motivo = "outro_nao_identificado"
        confianca = min(conf for _, conf in opinantes)
    elif len(opinantes) == 1:
        tipo_unico, conf_unica = opinantes[0]
        confianca = conf_unica
        if conf_unica >= CONFIANCA_MINIMA_LEITURA_UNICA:
            acordo = True
            motivo = "acordo_leitura_unica"
        else:
            motivo = "confianca_insuficiente"
    elif tipo1 == tipo2:
        acordo = True
        motivo = "acordo"
        confianca = min(conf1, conf2)
    else:
        motivo = "divergencia"
        confianca = min(conf1, conf2)
    tipo_acordo = opinantes[0][0] if acordo and opinantes else nome_original
    return {
        "tipo": tipo_acordo,
        "confianca": confianca,
        "acordo": acordo,
        "motivo": motivo,
        "tipos_permitidos": list(permitidos),
        "checagem_1": {
            "tipo": tipo1, "confianca": conf1,
            "provedor": provedor1, "modelo": modelo1,
        },
        "checagem_2": {
            "tipo": tipo2, "confianca": conf2,
            "provedor": provedor2, "modelo": modelo2,
        },
    }


def _decidir_tipo_documento(detalhes, tipo_oficial_bruto, tipos_permitidos, limiar=80):
    """Decide salvar ou revisar sem nunca sobrescrever o tipo oficial.

    Tipo oficial específico e permitido é preservado: a checagem confirma
    (acordo no mesmo tipo, confiança >= limiar → salva) ou desconfia
    (divergência/fora da regra/Outro → revisão mantendo o oficial).
    Reclassificação automática só para documento genérico, e só para tipo
    também permitido. Retorna ``(acao, tipo_final, motivo)`` com acao em
    {"salvar", "revisao"}.
    """
    permitidos = tuple(tipos_permitidos or ())
    oficial = normalizar_tipo_documento(tipo_oficial_bruto, "FII")
    especifico = bool(oficial) and oficial != "Outros" and not e_tipo_generico(
        tipo_oficial_bruto
    )
    if especifico and oficial not in permitidos:
        return "revisao", oficial, "oficial_fora_da_regra"
    if not detalhes.get("acordo"):
        tipo_final = oficial if especifico else (oficial or tipo_oficial_bruto)
        return "revisao", tipo_final, detalhes.get("motivo") or "sem_acordo"
    if int(detalhes.get("confianca", 0) or 0) < int(limiar):
        tipo_final = oficial if especifico else (oficial or tipo_oficial_bruto)
        return "revisao", tipo_final, "confianca_insuficiente"
    tipo_ia = detalhes.get("tipo")
    if tipo_ia not in permitidos:
        tipo_final = oficial if especifico else (oficial or tipo_oficial_bruto)
        return "revisao", tipo_final, "fora_da_regra"
    if especifico and tipo_ia != oficial:
        return "revisao", oficial, "divergencia_tipo_oficial"
    return "salvar", oficial if especifico else tipo_ia, detalhes.get("motivo") or "acordo"


def classificar_documento_fii_dupla(
    nome_original, texto_extraido, tipos_permitidos=None, session=None
):
    """Duas classificacoes independentes. Auto-save so se ambas concordarem.

    Retorna ``(tipo, confianca, acordo)``. Sem texto, sem chave ou tipos
    diferentes: ``acordo=False`` e o documento vai para revisao.
    """
    detalhes = _dupla_checagem_fii(
        nome_original, texto_extraido,
        tipos_permitidos=tipos_permitidos, session=session,
    )
    return detalhes["tipo"], detalhes["confianca"], detalhes["acordo"]


def _ler_resumo_ia(atual):
    """Lê o JSON existente sem permitir que uma etapa apague outra."""
    if isinstance(atual, dict):
        return dict(atual)
    try:
        dados = json.loads(atual or "{}")
        return dados if isinstance(dados, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _mesclar_resumo_ia(atual, novos=None, remover=()):
    """Mescla camadas do relatório, preservando extrações já confirmadas."""
    dados = _ler_resumo_ia(atual)
    for chave in remover:
        dados.pop(chave, None)
    dados.update(novos or {})
    return json.dumps(dados, ensure_ascii=False) if dados else None


def _resumo_dupla_checagem(detalhes, atual=None):
    """Persiste a checagem sem apagar a extração gerencial já coletada."""
    c1 = detalhes["checagem_1"]
    c2 = detalhes["checagem_2"]
    return _mesclar_resumo_ia(
        atual,
        {
            "checagem_1": {
                "tipo": c1["tipo"], "confianca": c1["confianca"],
                "provedor": c1.get("provedor"), "modelo": c1.get("modelo"),
            },
            "checagem_2": {
                "tipo": c2["tipo"], "confianca": c2["confianca"],
                "provedor": c2.get("provedor"), "modelo": c2.get("modelo"),
            },
            "acordo": bool(detalhes["acordo"]),
            "motivo_dupla_checagem": detalhes.get("motivo"),
        },
    )


def _chat_administrador():
    """Chat do administrador para alertas operacionais (nunca transmissao ampla)."""
    return (
        os.environ.get("TELEGRAM_ADMIN_ID")
        or getattr(config, "TELEGRAM_ADMIN_ID", None)
        or os.environ.get("TELEGRAM_CHAT_ID")
        or getattr(config, "TELEGRAM_CHAT_ID", None)
    )


def _enviar_mensagem_telegram(chat_id, mensagem, teclado=None, parse_mode=None):
    """Envia uma mensagem a UM chat específico. Retorna True em caso de sucesso."""
    if chat_id is None:
        return False
    token = (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip()
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN ausente; mensagem nao enviada.")
        return False
    payload = {"chat_id": chat_id, "text": mensagem}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if teclado:
        payload["reply_markup"] = json.dumps(teclado)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resposta = requests.post(url, data=payload, timeout=15)
        if resposta.status_code != 200:
            descricao = ""
            try:
                descricao = str(resposta.json().get("description") or "")
            except Exception:
                descricao = ""
            if parse_mode and resposta.status_code == 400 and (
                "can't parse entities" in descricao.lower()
                or "can't find end of the entity" in descricao.lower()
            ):
                payload_sem_md = {k: v for k, v in payload.items() if k != "parse_mode"}
                resposta_retry = requests.post(url, data=payload_sem_md, timeout=15)
                if resposta_retry.status_code == 200:
                    return True
            logger.warning(
                "Telegram recusou mensagem (status %s%s).",
                resposta.status_code,
                f": {descricao}" if descricao else "",
            )
            return False
        return True
    except Exception as e:
        # A URL contem o token do bot; registramos apenas o tipo do erro.
        logger.warning(
            "Falha ao enviar mensagem no Telegram (%s).", type(e).__name__
        )
        return False


def enviar_relatorio_processamento_documental(detalhes):
    """Envia ao administrador o resultado identificável de um lote documental.

    O histórico completo e estruturado fica no Neon para a Central; a mensagem
    do Telegram resume todos os itens do lote (máximo de 40).
    """
    chat_id = _chat_administrador()
    if not chat_id:
        logger.warning("Administrador não configurado; resumo documental não enviado.")
        return False

    fii = detalhes.get("fii") or {}
    acoes = detalhes.get("acoes") or {}
    linhas = [
        ("📑 Processamento documental com falhas"
         if any(lote.get("erros") or lote.get("erro") for lote in (fii, acoes))
         else "📑 Processamento documental concluído"),
        "",
        f"FIIs: {fii.get('processados', 0)} processados · {fii.get('salvo_drive', 0)} salvos · {fii.get('revisao', 0)} revisão · {fii.get('erros', 0)} erros",
        f"Ações: {acoes.get('processados', 0)} processadas · {acoes.get('salvo_drive', 0)} salvos · {acoes.get('revisao', 0)} revisão · {acoes.get('erros', 0)} erros",
    ]
    if os.getenv("ULTIMA_ENTREGA_IPE"):
        linhas.append("Última entrega no arquivo de ações da CVM: " + os.environ["ULTIMA_ENTREGA_IPE"])
    if os.getenv("RAD_COBERTURA"):
        linhas.append("Consulta de ações · " + os.environ["RAD_COBERTURA"])
    saldo = detalhes.get("saldo")
    if saldo is not None:
        linhas[0] = "📑 Processamento documental · " + detalhes.get("status", "lote")
        linhas.append(f"Fila restante: {saldo['acoes']} ações e {saldo['fii']} FIIs. "
                      f"Revisão manual: {saldo['revisao']}.")
        if saldo["acima_24h"]:
            linhas.append(f"⚠️ {saldo['acima_24h']} pendente(s) há mais de 24h desde a descoberta.")
        if saldo["sem_horario"]:
            linhas.append(f"Sem horário de descoberta: {saldo['sem_horario']}.")
    # Retry de erros (acoplado ao processamento das 20:30): o resumo leva
    # as contagens e o alerta quando há erro persistente (limite de
    # tentativas esgotado), para o administrador não depender do painel.
    retry = detalhes.get("retry_erros") or {}
    if retry:
        linhas.append(
            f"Retry de erros: {retry.get('tentados', 0)} tentados · "
            f"{retry.get('recuperados', 0)} recuperados · "
            f"{retry.get('ainda_em_erro', 0)} ainda em erro · "
            f"{retry.get('persistentes', 0)} persistentes"
        )
        if retry.get("persistentes"):
            linhas.append(
                "Atenção: há documento(s) em erro persistente (limite de "
                "retry esgotado) — ver log_erro com RETRY_ESGOTADO."
            )
    for lote in (fii, acoes):
        if lote.get("erro"):
            linhas.append(str(lote["erro"]))
    itens = list(fii.get("itens") or []) + list(acoes.get("itens") or [])
    if len(itens) > 40:
        linhas.append("Primeiros 40 itens abaixo. Lista completa na Central.")
        itens = itens[:40]
    if itens:
        linhas.extend(["", "Detalhes do lote:"])
        rotulos = {
            "SALVO_DRIVE": "salvo no Drive",
            "AGUARDANDO_REVISAO": "aguarda revisão",
            "SEM_PDF_FNET": "fonte FNET em formato estruturado",
            "ERRO_DOWNLOAD": "erro de download",
            "ERRO_DRIVE": "erro no Drive",
        }
        for item in itens[:40]:
            classe = "FII" if item.get("classe") == "FII" else "Ação"
            linhas.append(
                f"• {classe} {item.get('ticker', '—')} — "
                f"{item.get('tipo', 'Documento')} — "
                f"{rotulos.get(item.get('status'), item.get('status', 'processado'))}"
            )
    else:
        linhas.extend(["", "Nenhum item foi processado neste lote."])

    mensagem = "\n".join(linhas)
    entregue = _enviar_mensagem_telegram(chat_id, mensagem)
    from services.historico_operacional import registrar_notificacao
    registrar_notificacao(
        "RESUMO_PROCESSAMENTO_DOCUMENTAL",
        destinatario=chat_id,
        resumo=mensagem,
        enviada=entregue,
        erro=None if entregue else "TELEGRAM_SEND_FAILED",
        audiencia="ADMINISTRATIVA",
    )
    return entregue


def _enviar_foto_telegram(chat_id, ticker, foto, legenda, teclado=None, parse_mode=None):
    """Envia uma foto com legenda a UM chat e memoriza o ``file_id`` retornado."""
    if chat_id is None or not foto:
        return False
    token = (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip()
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN ausente; foto nao enviada.")
        return False
    payload = {"chat_id": chat_id, "caption": legenda}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if teclado:
        payload["reply_markup"] = json.dumps(teclado)
    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    arquivos = None
    if str(foto).startswith("drive:"):
        conteudo = obter_bytes_logo_drive(foto)
        if not conteudo:
            return False
        arquivos = {"photo": ("logo.png", conteudo, "image/png")}
    elif "img.logo.dev" in str(foto):
        conteudo = obter_bytes_logo_url(foto)
        if not conteudo:
            return False
        arquivos = {"photo": ("logo.png", conteudo, "image/png")}
    else:
        payload["photo"] = foto
    try:
        resposta = requests.post(
            url, data=payload, files=arquivos, timeout=15
        )
        if resposta.status_code != 200:
            descricao = ""
            try:
                descricao = str(resposta.json().get("description") or "")
            except Exception:
                descricao = ""
            logger.warning(
                "Telegram recusou foto (status %s%s); usando fallback textual.",
                resposta.status_code,
                f": {descricao}" if descricao else "",
            )
            if str(foto).startswith(("http://", "https://")):
                registrar_falha_logo(
                    ticker,
                    erro=f"HTTP {resposta.status_code}",
                    url_origem=foto,
                )
            elif not str(foto).startswith("drive:"):
                invalidar_file_id_logo(
                    ticker, erro=f"HTTP {resposta.status_code}"
                )
            return False
        try:
            fotos = resposta.json().get("result", {}).get("photo", [])
            if fotos:
                registrar_file_id_logo(ticker, fotos[-1].get("file_id"))
        except Exception:
            logger.debug("Nao foi possivel ler o file_id da foto enviada.")
        return True
    except Exception as e:
        # A URL contem o token do bot; registramos apenas o tipo do erro.
        logger.warning(
            "Falha ao enviar foto no Telegram (%s).", type(e).__name__
        )
        if str(foto).startswith(("http://", "https://")):
            registrar_falha_logo(ticker, erro=type(e).__name__, url_origem=foto)
        elif not str(foto).startswith("drive:"):
            invalidar_file_id_logo(ticker, erro=type(e).__name__)
        return False


def enviar_alerta_revisao_telegram(
    ticker, nome_doc, link_pdf, file_id, db_id, checagens=None
):
    """Envia ao administrador a mensagem interativa de revisao manual."""
    chat_id = _chat_administrador()
    if not chat_id:
        logger.warning("Administrador nao configurado. Alerta nao enviado.")
        return False

    teclado = {
        "inline_keyboard": [
            [{"text": "✅ Classificar Arquivo", "callback_data": f"rev_app_{db_id}"}],
            [{"text": "🗑️ Apagar Lixo", "callback_data": f"rev_del_{db_id}"}],
        ]
    }

    leituras = f"📄 **Leitura Inicial:** `{nome_doc}`"
    if checagens and len(checagens) == 2:
        checagem_1, checagem_2 = checagens
        leituras = (
            "🤖 **Duas checagens da IA**\n"
            f"1️⃣ `{checagem_1.get('tipo', 'Documento')}` "
            f"({int(checagem_1.get('confianca', 0) or 0)}%)\n"
            f"2️⃣ `{checagem_2.get('tipo', 'Documento')}` "
            f"({int(checagem_2.get('confianca', 0) or 0)}%)"
        )

    mensagem = (
        f"🚨 **Documento Suspeito Identificado!**\n\n"
        f"A B3 diz que é de `{ticker}`, mas as duas checagens da IA "
        f"discordaram ou ficaram incertas.\n"
        f"{leituras}\n\n"
        f"🔗 [Clique aqui para ler o PDF]({link_pdf})\n\n"
        f"O que faremos com ele?"
    )
    media = ""
    if (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip():
        media = obter_media_logo_rapida(ticker)
    if media and _enviar_foto_telegram(
        chat_id, ticker, media, mensagem, teclado=teclado, parse_mode="Markdown"
    ):
        from services.historico_operacional import registrar_notificacao
        registrar_notificacao("DOCUMENTO_PARA_REVISAO", ticker=ticker, destinatario=chat_id,
                              resumo=f"{nome_doc}: enviado para revisão", enviada=True)
        return True
    entregue = _enviar_mensagem_telegram(
        chat_id, mensagem, teclado=teclado, parse_mode="Markdown"
    )
    from services.historico_operacional import registrar_notificacao
    registrar_notificacao("DOCUMENTO_PARA_REVISAO", ticker=ticker, destinatario=chat_id,
                          resumo=f"{nome_doc}: alerta de revisão", enviada=entregue,
                          erro=None if entregue else "TELEGRAM_SEND_FAILED")
    return entregue


def _destinatarios_do_ativo(ativo_id):
    """Usuarios aprovados e ativos que acompanham o ativo (vinculo confiavel)."""
    from pipeline_dados.repositorio_favoritos import RepositorioFavoritos

    return RepositorioFavoritos().usuarios_que_acompanham(ativo_id)


def notificar_documento_disponivel(
    ativo_id, ticker, nome_doc, data_publicacao=None, url_pdf=None
):
    """Notifica INDIVIDUALMENTE os seguidores de um ativo sobre um novo documento.

    A lista de destinatarios vem de ``usuarios_que_acompanham`` (vinculo
    persistente e aprovado); nao existe transmissao ampla. Sem associacao
    confiavel (ativo ausente ou nenhum seguidor), nada e enviado. Retorna a
    quantidade de mensagens entregues.
    """
    if ativo_id is None or not ticker:
        return 0
    try:
        destinatarios = _destinatarios_do_ativo(ativo_id)
    except Exception:
        logger.warning(
            "Falha ao resolver seguidores do ativo; documento nao distribuido",
            exc_info=True,
        )
        return 0

    data = None
    try:
        data = data_publicacao.strftime("%d/%m/%Y")
    except (AttributeError, ValueError):
        data = None

    linhas = [
        "📄 Novo documento disponível",
        "",
        f"🏢 Ativo: {ticker}",
        f"🏷️ Tipo: {nome_doc or 'Não informado'}",
    ]
    if data:
        linhas.append(f"🗓️ Publicação: {data}")
    if url_pdf:
        linhas.extend(["", f"🔗 {url_pdf}"])
    mensagem = "\n".join(linhas)
    teclado = {
        "inline_keyboard": [
            [
                {
                    "text": "📄 Ver novos documentos",
                    "callback_data": "novos_documentos",
                }
            ]
        ]
    }

    media = ""
    if (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip():
        media = obter_media_logo_rapida(ticker)

    enviados = 0
    for usuario in destinatarios:
        destino = getattr(usuario, "telegram_chat_id", None) or getattr(
            usuario, "telegram_user_id", None
        )
        if destino is None:
            continue
        entregue = False
        if media:
            entregue = _enviar_foto_telegram(
                destino, ticker, media, mensagem, teclado=teclado
            )
        if not entregue:
            entregue = _enviar_mensagem_telegram(destino, mensagem, teclado=teclado)
        from services.historico_operacional import registrar_notificacao
        registrar_notificacao("NOVO_DOCUMENTO", ticker=ticker, destinatario=destino,
                              resumo=f"{nome_doc or 'Documento'}", enviada=entregue,
                              erro=None if entregue else "TELEGRAM_SEND_FAILED")
        if entregue:
            enviados += 1
    return enviados

# ==========================================
# CAMADA 1: COLETA
# ==========================================
def rotina_de_coleta_b3(dias=30, session=None, capturar_tudo=None):
    from pipeline_dados.coletor_fnet import ColetorFnet

    return ColetorFnet(session=session, capturar_tudo=capturar_tudo).coletar(dias=dias)

# ==========================================
# CAMADA 2 E 3: PROCESSAMENTO E REVISÃO
# ==========================================
class ResultadoProcessamento:
    """Contagens da esteira Drive/IA. Nao afirma sucesso se a fila estiver vazia."""

    def __init__(self, status_fila="PENDENTE"):
        self.status_fila = status_fila
        self.fila = 0
        self.lote = 0
        self.processados = 0
        self.salvo_drive = 0
        self.revisao = 0
        self.erros = 0
        self.sem_fonte = 0
        self.adiados = 0
        self.notificados = 0
        self.erro = None
        # Mantém a auditoria do lote curta e suficiente para Telegram/Central.
        self.itens = []

    def registrar_item(self, *, ticker, tipo, status):
        if len(self.itens) >= 40:
            return
        self.itens.append({
            "ticker": str(ticker or "—"),
            "tipo": str(tipo or "Documento"),
            "classe": "FII" if self.status_fila == "PENDENTE" else "ACAO",
            "status": str(status or "PROCESSADO"),
        })

    def mensagem_telegram(self):
        etiqueta = self.status_fila
        if self.erro:
            pendentes = max(0, self.fila - self.processados)
            return (
                f"Processamento da fila ({etiqueta}) interrompido.\n"
                f"Motivo: {self.erro}\n"
                f"Na fila: {self.fila}\n"
                f"Selecionados neste lote: {self.lote}\n"
                f"Processados: {self.processados}\n"
                f"Pendentes preservados: {pendentes}\n"
                f"Erros: {self.erros}"
            )
        if self.fila == 0:
            return (
                f"Processamento da fila ({etiqueta}): nenhum documento "
                f"{etiqueta}. Nada processado."
            )
        return (
            f"Processamento da fila ({etiqueta}).\n"
            f"Na fila: {self.fila}\n"
            f"Selecionados neste lote: {self.lote}\n"
            f"Processados: {self.processados}\n"
            f"Salvos no Drive: {self.salvo_drive}\n"
            f"Enviados para revisao: {self.revisao}\n"
            f"Erros: {self.erros}\n"
            f"Aguardando link oficial: {self.sem_fonte}\n"
            f"Adiados por fonte temporariamente indisponivel: {self.adiados}\n"
            f"Seguidores notificados: {self.notificados}"
        )


def _selecionar_lote_documental(consulta, limite):
    """Seleciona uma página estável; itens concluídos saem da próxima consulta."""
    tamanho = max(1, min(int(limite), 20))
    total = consulta.count()
    doc = DocumentosQualitativos
    tipo = func.lower(doc.tipo_documento)
    dia = func.coalesce(doc.data_entrega, doc.data_publicacao)
    urgente = tipo.in_(("fato relevante", "aviso aos acionistas", "aviso aos cotistas",
                        "rendimentos", "nova emissao de cotas", "nova emissão de cotas",
                        "relatorio gerencial", "relatório gerencial", "apresentação de resultados",
                        "comunicado ao mercado", "demonstracoes financeiras"))
    recente = dia >= hoje_brasilia() - timedelta(days=1)
    prioridade = case((recente & (tipo == "fato relevante"), 0),
                      (recente & urgente, 1), else_=2)
    ids = [doc.id for doc in consulta.order_by(
        prioridade, doc.data_atualizacao.asc(), doc.id.asc(),
    ).limit(tamanho).all()]
    return total, ids


# --- Retry de documentos em erro (item 11 do espaço) -----------------------
# A rotina de pendentes só seleciona PENDENTE/PENDENTE_ACAO: quem cai em
# ERRO_DOWNLOAD/ERRO_DRIVE virava estado final e nenhum job voltava a
# tentar (auditoria de 08/12/2026: 20 de 100 documentos em ERRO_DOWNLOAD
# e 56% sem processamento completo). O retry abaixo repõe o documento na
# fila normal (no máximo 1 vez por dia, com limite de tentativas) e deixa
# o fluxo normal de download/upload/processamento fazer o resto — nenhuma
# lógica de download, Drive ou IA é duplicada aqui.
STATUS_ERRO_RETRY = ("ERRO_DOWNLOAD", "ERRO_DRIVE")
MAX_TENTATIVAS_RETRY = 3
LIMITE_RETRY_DIARIO = 20
MARCADOR_RETRY_ESGOTADO = "RETRY_ESGOTADO"


class ResultadoRetryDocumentos:
    """Contagens do retry de documentos em erro."""

    def __init__(self):
        self.fila = 0
        self.tentados = 0
        self.recuperados = 0
        self.ainda_em_erro = 0
        self.adiados = 0
        self.esgotados = 0
        self.persistentes = 0
        self.erro = None
        self.itens = []

    def registrar_item(self, *, ticker, tipo, status):
        if len(self.itens) >= 40:
            return
        self.itens.append({
            "ticker": str(ticker or "—"),
            "tipo": str(tipo or "Documento"),
            "status": str(status or "PROCESSADO"),
        })

    def detalhes_painel(self):
        return {
            "fila": self.fila,
            "tentados": self.tentados,
            "recuperados": self.recuperados,
            "ainda_em_erro": self.ainda_em_erro,
            "adiados": self.adiados,
            "esgotados": self.esgotados,
            "persistentes": self.persistentes,
        }

    def mensagem_telegram(self):
        if self.erro:
            return (
                "Retry de documentos em erro interrompido.\n"
                f"Motivo: {self.erro}\n"
                f"Elegiveis hoje: {self.fila}\n"
                f"Tentados: {self.tentados}\n"
                f"Recuperados: {self.recuperados}\n"
                f"Ainda em erro: {self.ainda_em_erro}"
            )
        linhas = [
            "Retry de documentos em erro.",
            f"Elegiveis hoje: {self.fila}",
            f"Tentados: {self.tentados}",
            f"Recuperados: {self.recuperados}",
            f"Ainda em erro: {self.ainda_em_erro}",
            f"Adiados (ainda pendentes): {self.adiados}",
            f"Esgotaram o limite nesta execucao: {self.esgotados}",
            f"Erros persistentes no total: {self.persistentes}",
        ]
        if self.fila == 0 and self.persistentes == 0:
            return (
                "Retry de documentos em erro: nenhum documento em "
                "ERRO_DOWNLOAD/ERRO_DRIVE elegivel hoje."
            )
        if self.persistentes:
            linhas.append(
                "Os persistentes precisam de intervencao manual "
                "(ver log_erro com RETRY_ESGOTADO)."
            )
        return "\n".join(linhas)


def _agora_brt(agora=None):
    """Horário atual de Brasília (naive). O Brasil não tem horário de
    verão desde 2019, então UTC-3 é fixo."""
    if agora is not None:
        return agora
    return datetime.now(timezone.utc) - timedelta(hours=3)


def _inicio_dia_brt(agora=None):
    """00:00 de hoje em Brasília (naive), para o limite de 1 retry/dia."""
    return _agora_brt(agora).replace(hour=0, minute=0, second=0, microsecond=0)


def _selecionar_erros_para_retry(session, agora=None, limite=LIMITE_RETRY_DIARIO):
    """Documentos em ERRO_DOWNLOAD/ERRO_DRIVE elegíveis para retry hoje:
    abaixo do limite de tentativas e sem tentativa no dia corrente."""
    inicio_dia = _inicio_dia_brt(agora)
    consulta = session.query(DocumentosQualitativos.id).filter(
        DocumentosQualitativos.status_processamento.in_(STATUS_ERRO_RETRY),
        DocumentosQualitativos.tentativas_retry < MAX_TENTATIVAS_RETRY,
        or_(
            DocumentosQualitativos.ultimo_retry_em.is_(None),
            DocumentosQualitativos.ultimo_retry_em < inicio_dia,
        ),
    )
    total = consulta.count()
    ids = [doc.id for doc in consulta.order_by(
        DocumentosQualitativos.data_atualizacao.asc(),
        DocumentosQualitativos.id.asc(),
    ).limit(max(1, min(int(limite), 20))).all()]
    return total, ids


def _repor_documento_na_fila(session, doc, agora):
    """Repõe um documento em erro na fila normal e conta a tentativa.

    FII (tem id_b3, processado pela rotina de PENDENTE) volta como
    PENDENTE; ação (sem id_b3, processada pela rotina de PENDENTE_ACAO)
    volta como PENDENTE_ACAO. A tentativa é gravada ANTES do
    processamento, então mesmo que o processamento quebre no meio o
    documento não é tentado de novo no mesmo dia.
    """
    destino = "PENDENTE" if doc.id_b3 else "PENDENTE_ACAO"
    doc.status_processamento = destino
    doc.tentativas_retry = (doc.tentativas_retry or 0) + 1
    doc.ultimo_retry_em = _agora_brt(agora)
    session.commit()
    return destino


def rotina_retry_erros_documentos(session=None, agora=None, limite=LIMITE_RETRY_DIARIO):
    """Retry diário de documentos em ERRO_DOWNLOAD/ERRO_DRIVE.

    No máximo 1 tentativa por documento por dia e no máximo
    MAX_TENTATIVAS_RETRY tentativas no total; depois do limite o
    documento fica marcado como erro persistente (log_erro com
    RETRY_ESGOTADO) e não é mais tentado automaticamente. Cada
    documento reposto é processado pela rotina normal da sua fila
    (rotina_processar_pendentes para FII, rotina_processar_acoes para
    ações), por documento_id — a fila regular não é drenada.
    """
    resultado = ResultadoRetryDocumentos()
    agora = _agora_brt(agora)
    sessao_propria = session is None
    session_fila = session or SessionDB()
    try:
        resultado.fila, erros_ids = _selecionar_erros_para_retry(
            session_fila, agora=agora, limite=limite
        )
        resultado.persistentes = session_fila.query(DocumentosQualitativos).filter(
            DocumentosQualitativos.status_processamento.in_(STATUS_ERRO_RETRY),
            DocumentosQualitativos.tentativas_retry >= MAX_TENTATIVAS_RETRY,
        ).count()
    finally:
        if sessao_propria:
            session_fila.close()

    logger.info("Retry de erros: %s documento(s) elegiveis hoje.", resultado.fila)
    if not erros_ids:
        return resultado

    for doc_id in erros_ids:
        # Sessão exclusiva por documento, como nas rotinas de pendentes.
        sessao_doc = session if session is not None else SessionDB()
        try:
            doc = sessao_doc.query(DocumentosQualitativos).filter_by(id=doc_id).first()
            if not doc:
                continue
            ticker = doc.ativo.ticker
            tipo = doc.tipo_documento
            destino = _repor_documento_na_fila(sessao_doc, doc, agora)
        finally:
            if session is None:
                sessao_doc.close()

        # Processa pela rotina normal da fila (sessão própria da rotina).
        try:
            if destino == "PENDENTE":
                parcial = rotina_processar_pendentes(documento_id=doc_id)
            else:
                parcial = rotina_processar_acoes(documento_id=doc_id)
        except Exception:
            logger.exception("Retry do documento %s falhou antes de processar.", doc_id)
            resultado.erro = (
                "Falha ao processar documento em retry; "
                "demais mantidos para amanha."
            )
            break
        if getattr(parcial, "erro", None):
            resultado.erro = parcial.erro
            logger.warning(
                "Retry interrompido pela rotina (%s); demais mantidos.",
                parcial.erro,
            )
            break

        resultado.tentados += 1
        # Lê o status final (a rotina gravou na própria sessão).
        sessao_final = session if session is not None else SessionDB()
        try:
            final = sessao_final.query(DocumentosQualitativos).filter_by(id=doc_id).first()
            if not final:
                continue
            status_final = final.status_processamento
            if status_final in ("SALVO_DRIVE", "AGUARDANDO_REVISAO", "FORA_DA_REGRA"):
                # FORA_DA_REGRA: legado arquivado pela regra do usuário,
                # resolvido sem alerta — não é erro nem adiamento.
                resultado.recuperados += 1
            elif status_final in STATUS_ERRO_RETRY:
                resultado.ainda_em_erro += 1
                if (final.tentativas_retry or 0) >= MAX_TENTATIVAS_RETRY:
                    resultado.esgotados += 1
                    marcador = (
                        f"{MARCADOR_RETRY_ESGOTADO} apos "
                        f"{final.tentativas_retry} tentativas"
                    )
                    if marcador not in (final.log_erro or ""):
                        final.log_erro = (
                            ((final.log_erro or "") + " | " + marcador)
                            if final.log_erro else marcador
                        )[:2000]
                        sessao_final.commit()
            else:
                # Voltou a ficar pendente (ex.: fonte temporariamente
                # indisponível): o fluxo normal cuida dele depois.
                resultado.adiados += 1
            resultado.registrar_item(ticker=ticker, tipo=tipo, status=status_final)
        finally:
            if session is None:
                sessao_final.close()

    # Persistentes no total, para o alerta (inclui os que já estavam no
    # limite antes desta execução).
    sessao_contagem = session if session is not None else SessionDB()
    try:
        resultado.persistentes = sessao_contagem.query(DocumentosQualitativos).filter(
            DocumentosQualitativos.status_processamento.in_(STATUS_ERRO_RETRY),
            DocumentosQualitativos.tentativas_retry >= MAX_TENTATIVAS_RETRY,
        ).count()
    finally:
        if session is None:
            sessao_contagem.close()

    logger.info(
        "Retry de erros encerrado: tentados=%s recuperados=%s ainda_em_erro=%s "
        "esgotados=%s persistentes=%s",
        resultado.tentados,
        resultado.recuperados,
        resultado.ainda_em_erro,
        resultado.esgotados,
        resultado.persistentes,
    )
    return resultado


def _baixar_pdf_cvm(url_pdf, *, tentativas=3, timeout=(10, 45)):
    """Baixa um PDF da CVM com repetição e distingue falha temporária.

    A CVM pode demorar ou limitar requisições por alguns minutos. Nesses casos o
    documento deve continuar pendente para a próxima rodada, sem transformar uma
    indisponibilidade externa isolada em falha de todo o workflow.
    """
    if not origem_permitida(url_pdf):
        return None, "Origem documental não autorizada", False
    codigos_temporarios = {408, 425, 429, 500, 502, 503, 504}
    ultimo_erro = None
    for tentativa in range(1, max(1, int(tentativas)) + 1):
        try:
            resposta = requests.get(url_pdf, timeout=timeout, allow_redirects=False, stream=True)
            try:
                if resposta.status_code == 200:
                    return ler_limitado(resposta), None, False
            finally:
                resposta.close()
            ultimo_erro = f"HTTP {resposta.status_code}"
            temporario = resposta.status_code in codigos_temporarios
            if not temporario:
                return None, ultimo_erro, False
        except (requests.Timeout, requests.ConnectionError) as exc:
            ultimo_erro = type(exc).__name__
        except ErroFormatoPDFPublico as exc:
            return None, str(exc), False
        except (requests.RequestException, ValueError) as exc:
            return None, type(exc).__name__, False

        if tentativa < tentativas:
            time.sleep(min(2 ** (tentativa - 1), 4))
    return None, ultimo_erro or "fonte temporariamente indisponivel", True


def _nome_revisao(ticker, tipo_documento, data_referencia, identificador):
    """Nome único e rastreável para não juntar documentos distintos no Drive."""
    return (
        f"REVISAR_{ticker}_{tipo_documento}_{data_referencia}_"
        f"{identificador}.pdf"
    )


def reclassificar_apresentacoes_resultados_acoes(session=None):
    """Corrige títulos inequivocos de resultados sem alterar comunicados genéricos."""
    from pipeline_dados.tipos_documento import tipo_por_assunto_acao

    propria = session is None
    session = session or SessionDB()
    atualizados = 0
    try:
        documentos = (
            session.query(DocumentosQualitativos)
            .join(Ativo)
            .filter(Ativo.tipo == "ACAO")
            .filter(DocumentosQualitativos.tipo_documento.in_((
                "Comunicado ao Mercado", "Comunicado Ao Mercado"
            )))
            .all()
        )
        for documento in documentos:
            tipo = tipo_por_assunto_acao(documento.assunto)
            if tipo:
                documento.tipo_documento = tipo
                atualizados += 1
        if atualizados:
            session.commit()
        return atualizados
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()



def _vincular_pdf(session, doc, gerente, link):
    """Não fundir documentos de protocolos diferentes que usam o mesmo PDF."""
    from services.datas_documentais import data_fonte
    doc.url_pdf = link
    meta = getattr(gerente, "ultimo_pdf", None)
    if not isinstance(meta, dict):
        return
    doc.drive_criado_em = data_fonte(meta.get("createdTime"))[1]
    resumo = meta.get("sha256Checksum")
    if resumo:
        # O índice legado de hash é único. A cópia de outro protocolo fica
        # rastreável no Drive sem perder o vínculo nem violar a constraint.
        with session.no_autoflush:
            outro = session.query(DocumentosQualitativos.id).filter(
                DocumentosQualitativos.hash_sha256 == resumo,
                DocumentosQualitativos.id != doc.id,
            ).first()
        doc.hash_sha256 = None if outro else resumo


def rotina_processar_pendentes(documento_id: int | None = None, ticker: str | None = None,
                              limite: int = 20, prazo=None):
    """Processa pendentes FII, opcionalmente de um único documento ou ativo."""
    resultado = ResultadoProcessamento("PENDENTE")
    ticker = str(ticker or "").strip().upper() or None
    session_fila = SessionDB()
    try:
        consulta = session_fila.query(DocumentosQualitativos.id).filter(
            DocumentosQualitativos.status_processamento == "PENDENTE"
        )
        if documento_id is not None:
            consulta = consulta.filter(DocumentosQualitativos.id == documento_id)
        if ticker:
            consulta = consulta.join(Ativo).filter(Ativo.ticker == ticker)
        total_pendente = consulta.count()
        consulta_pronta = consulta.filter(
            DocumentosQualitativos.id_b3.isnot(None),
            DocumentosQualitativos.id_b3 != "",
        )
        resultado.fila, pendentes_ids = _selecionar_lote_documental(
            consulta_pronta, limite
        )
        resultado.sem_fonte = max(0, total_pendente - resultado.fila)
        # Tipos permitidos da regra salva: a dupla checagem só opina entre
        # eles e legado específico fora da regra não gera alerta.
        tipos_permitidos = _tipos_permitidos("FII", session=session_fila)
    finally:
        session_fila.close()

    resultado.lote = len(pendentes_ids)
    logger.info("Fila PENDENTE%s: %s documento(s), lote=%s", f" de {ticker}" if ticker else "", resultado.fila, resultado.lote)
    if not pendentes_ids:
        return resultado

    from modules.GoogleDriveManager import GoogleDriveManager

    b3 = FnetDownloader()
    drive_manager = GoogleDriveManager()

    print(f"⚙️ Processando {len(pendentes_ids)} documentos na fila...")

    for doc_id in pendentes_ids:
        if prazo is not None and time.monotonic() >= prazo:
            break
        temp_filename = None
        # 2. 🟢 ABRE UMA NOVA SESSÃO EXCLUSIVA PARA ESTE ARQUIVO
        session = SessionDB()
        notificacao = None
        try:
            doc_db = (session.query(DocumentosQualitativos)
                      .filter_by(id=doc_id, status_processamento=resultado.status_fila)
                      .with_for_update(skip_locked=True).first())
            if not doc_db:
                continue

            ticker = doc_db.ativo.ticker
            id_doc = doc_db.id_b3
            competencia = doc_db.data_referencia or doc_db.data_publicacao
            data_ref = competencia.strftime("%d-%m-%Y")

            # Refitro da regra: legado com tipo oficial específico fora dos
            # tipos permitidos é arquivado com registro, sem download, sem
            # IA e sem alerta — a descoberta já filtra, isto cobre a fila
            # antiga e o retry. Documento genérico continua o fluxo (a
            # reclassificação só pode cair em tipo permitido).
            oficial_doc = normalizar_tipo_documento(doc_db.tipo_documento, "FII")
            if (
                oficial_doc
                and oficial_doc != "Outros"
                and not e_tipo_generico(doc_db.tipo_documento)
                and oficial_doc not in tipos_permitidos
            ):
                doc_db.status_processamento = "FORA_DA_REGRA"
                doc_db.log_erro = (
                    f"Tipo oficial '{oficial_doc}' fora dos tipos permitidos "
                    "da regra de documentos FII; arquivado sem processar."
                )[:2000]
                session.commit()
                resultado.processados += 1
                resultado.registrar_item(
                    ticker=ticker, tipo=doc_db.tipo_documento,
                    status=doc_db.status_processamento,
                )
                logger.info(
                    "Documento %s (%s) arquivado FORA_DA_REGRA: tipo %s",
                    doc_id, ticker, oficial_doc,
                )
                continue

            print(f"🔄 Processando fila: {ticker} (ID {id_doc})...")

            pdf_bytes = b3.baixar_pdf(id_doc, max_bytes=32 * 1024 * 1024)
            if not pdf_bytes:
                formato_estruturado = b3.ultimo_erro == "FORMATO_NAO_PDF"
                doc_db.status_processamento = (
                    "SEM_PDF_FNET" if formato_estruturado else "ERRO_DOWNLOAD"
                )
                doc_db.log_erro = b3.ultimo_erro
                session.commit()
                if not formato_estruturado:
                    resultado.erros += 1
                resultado.processados += 1
                resultado.registrar_item(
                    ticker=ticker, tipo=doc_db.tipo_documento,
                    status=doc_db.status_processamento,
                )
                continue

            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
                temp_filename = f.name
                f.write(pdf_bytes)

            # Primeiras páginas de verdade (o prompt promete 12): capa
            # sozinha induziu "Prospecto" num gerencial (KNRI11).
            texto_pdf = _extrair_texto_paginas(
                pdf_bytes, max_paginas=PAGINAS_MAX_CLASSIFICACAO
            )

            # ==========================================
            # 🤖 CAMADA HÍBRIDA DE IA E AUTO-SAVE
            # ==========================================
            texto_pdf = texto_pdf.strip()
            detalhes = _dupla_checagem_fii(
                doc_db.tipo_documento, texto_pdf,
                tipos_permitidos=tipos_permitidos,
            )
            confianca = detalhes["confianca"]
            acao, nome_limpo, motivo_decisao = _decidir_tipo_documento(
                detalhes, doc_db.tipo_documento, tipos_permitidos, limiar=80
            )
            nome_limpo = nome_limpo or "Outros"

            mes_pasta = competencia.strftime("%Y-%m")
            if acao == "salvar" and texto_pdf:
                print(f"🤖 IA tem {confianca}% de certeza. Auto-salvando '{nome_limpo}' para {ticker}...")
                link_gerado = drive_manager.upload_pdf_organizado(
                    caminho_arquivo=temp_filename,
                    documento_id=doc_id,
                    nome_arquivo=f"{nome_limpo}_{data_ref}_{id_doc}.pdf",
                    ticker=ticker,
                    mes_ref=mes_pasta,
                    tipo_ativo=doc_db.ativo.tipo 
                )

                if link_gerado:
                    _vincular_pdf(session, doc_db, drive_manager, link_gerado)
                    doc_db.tipo_documento = nome_limpo
                    doc_db.status_processamento = "SALVO_DRIVE"
                    print(f"✅ Sucesso (Auto-save): {ticker} -> {nome_limpo}")

                    if "gerencial" in nome_limpo.lower() or "fato" in nome_limpo.lower():
                        print(f"🧠 Sugando texto profundo do PDF para a IA...")
                        extracao = None
                        try:
                            with open(temp_filename, "rb") as arquivo_pdf:
                                doc_db.texto_extraido = extrair_texto_rag(arquivo_pdf.read())
                            if not doc_db.texto_extraido:
                                doc_db.texto_extraido = _compactar_texto_rag(texto_pdf)
                            try:
                                extracao = gerar_resumo_fii_para_imagem(ticker, doc_db.texto_extraido or texto_pdf)
                                if extracao:
                                    doc_db.resumo_ia = _mesclar_resumo_ia(
                                        doc_db.resumo_ia,
                                        {"extracao_gerencial": extracao},
                                    )
                            except Exception:
                                logger.warning("Extração gerencial (resumo) do FII %s indisponível", ticker, exc_info=True)
                            resultado_extracao = None
                            # Extração estruturada (WALT, alavancagem, inquilinos,
                            # vacância) por dupla checagem de IA, somente para
                            # relatório gerencial NOVO. Não reextrai documento
                            # já processado (dedup por id_b3) e nunca derruba
                            # o processamento do documento se a extração falhar.
                            if "gerencial" in nome_limpo.lower():
                                try:
                                    from services.extracao_gerencial_fiis import (
                                        processar_extracao_gerencial,
                                    )

                                    def _abrir_planilha():
                                        from modules.utils import conectar_gspread

                                        return conectar_gspread().open_by_url(
                                            config.SPREADSHEET_URL
                                        )

                                    resultado_extracao = processar_extracao_gerencial(
                                        ticker,
                                        doc_db.texto_extraido or texto_pdf,
                                        id_doc,
                                        nome_limpo,
                                        url_pdf=link_gerado,
                                        abrir_planilha=_abrir_planilha,
                                        resumo_ia_existente=doc_db.resumo_ia,
                                        # Segmentos do resumo do gerencial: fundo de
                                        # papel pula WALT/inquilinos/vacância sem IA
                                        # e extrai só a alavancagem (trava por campo).
                                        tipo_fundo=(extracao or {}).get("segmentos"),
                                    )
                                    doc_db.resumo_ia = _mesclar_resumo_ia(
                                        doc_db.resumo_ia,
                                        {"extracao_gerencial_dados": {
                                            "documento_id_b3": resultado_extracao.get("documento_id_b3"),
                                            "status": resultado_extracao.get("status"),
                                            "extracao": resultado_extracao.get("extracao"),
                                            "divergencias": resultado_extracao.get("divergencias") or [],
                                            "problemas": resultado_extracao.get("problemas") or [],
                                        }},
                                    )
                                    print(
                                        f"🧾 Extração gerencial {ticker}: "
                                        f"{resultado_extracao.get('status')}"
                                    )
                                except Exception:
                                    logger.warning(
                                        "Extração gerencial do FII %s indisponível",
                                        ticker, exc_info=True,
                                    )
                            # Auditoria de completude DEPOIS das duas
                            # extrações, unindo o que já existe no Neon
                            # (P/VP/DY/liquidez do snapshot, patrimônio,
                            # classificação aplicada, nome do catálogo) com
                            # as evidências do gerencial, e medindo a
                            # cobertura pelo tipo do fundo (papel: WALT/
                            # inquilinos/vacância são N/A, alavancagem não).
                            # Antes ela recebia só 5 campos deste documento
                            # e cobrava 11 de todo fundo: COMPLETO era
                            # inalcançável (0/31, 29 REVISAR em 14/12/2026).
                            try:
                                from services.auditoria_completude_ativos import (
                                    auditar_fii,
                                )
                                auditar_fii(
                                    session, ticker,
                                    extracao_gerencial=extracao,
                                    extracao_estruturada=(
                                        (resultado_extracao or {}).get("extracao")
                                    ),
                                    documento=f"gerencial {data_ref} id_b3 {id_doc}",
                                    registrar=True,
                                    ia_status=(
                                        "CONCLUIDA"
                                        if extracao or resultado_extracao
                                        else "NAO_SOLICITADA"
                                    ),
                                )
                            except Exception:
                                logger.warning(
                                    "Auditoria de completude do FII %s indisponível",
                                    ticker, exc_info=True,
                                )
                        except Exception as e:
                            print(f"⚠️ Erro ao extrair RAG ({type(e).__name__}). Plano B (PyPDF2)...")
                            doc_db.texto_extraido = _compactar_texto_rag(texto_pdf)
                    else:
                        doc_db.texto_extraido = None
                    notificacao = {
                        "ativo_id": doc_db.ativo_id,
                        "ticker": ticker,
                        "nome_doc": nome_limpo,
                        "data_publicacao": doc_db.data_publicacao,
                        "url_pdf": link_gerado,
                    }
                else:
                    doc_db.status_processamento = "ERRO_DRIVE"
                    resultado.erros += 1

            else:
                print(f"⚠️ IA incerta ({confianca}%, {motivo_decisao}). Enviando para revisão manual mantendo o tipo oficial '{nome_limpo}'...")
                file_id, link_gerado = drive_manager.upload_pdf_revisao(
                    caminho_arquivo=temp_filename,
                    documento_id=doc_id,
                    nome_arquivo=_nome_revisao(
                        ticker, nome_limpo, data_ref, id_doc
                    ),
                )

                if file_id:
                    doc_db.status_processamento = "AGUARDANDO_REVISAO"
                    _vincular_pdf(session, doc_db, drive_manager, link_gerado)
                    doc_db.resumo_ia = _resumo_dupla_checagem(
                        detalhes, doc_db.resumo_ia
                    )
                    try:
                        enviar_alerta_revisao_telegram(
                            ticker,
                            nome_limpo,
                            link_gerado,
                            file_id,
                            doc_db.id,
                            checagens=(
                                detalhes["checagem_1"],
                                detalhes["checagem_2"],
                            ),
                        )
                    except Exception:
                        logger.warning(
                            "Documento %s salvo para revisão, mas o alerta do "
                            "Telegram falhou.",
                            doc_db.id,
                            exc_info=True,
                        )
                else:
                    doc_db.status_processamento = "ERRO_DRIVE"
                    resultado.erros += 1

            # 3. 💾 SALVA O PROGRESSO DESTE ARQUIVO E DELETA O TEMPORÁRIO
            session.commit()
            resultado.salvo_drive += int(doc_db.status_processamento == "SALVO_DRIVE")
            resultado.revisao += int(doc_db.status_processamento == "AGUARDANDO_REVISAO")
            resultado.processados += 1
            resultado.registrar_item(
                ticker=ticker, tipo=doc_db.tipo_documento,
                status=doc_db.status_processamento,
            )
            if notificacao:
                resultado.notificados += notificar_documento_disponivel(**notificacao)
            time.sleep(6)

        except IAIndisponivelError:
            session.rollback()
            resultado.erros += 1
            resultado.erro = "IA indisponível para dupla classificação FII. Documentos restantes mantidos na fila."
            logger.warning("%s Documento=%s", resultado.erro, doc_id)
            break
        except Exception as e:
            # Se der um erro bizarro, cancela SÓ este documento e continua vivo!
            print(f"❌ Erro crítico ao processar o documento {doc_id}: {e}")
            session.rollback()
            resultado.erros += 1
            try:
                # Mantém o item pendente, mas permite que o próximo lote avance.
                pendente = session.query(DocumentosQualitativos).filter_by(id=doc_id).first()
                if pendente and pendente.status_processamento == "PENDENTE":
                    pendente.data_atualizacao = datetime.now()
                    pendente.log_erro = type(e).__name__
                    session.commit()
            except Exception:
                session.rollback()
        finally:
            session.close()
            if temp_filename:
                try:
                    os.remove(temp_filename)
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning("Falha ao remover PDF temporário do documento %s", doc_id)
    logger.info(
        "Fila PENDENTE encerrada: processados=%s salvo_drive=%s revisao=%s erros=%s notificados=%s",
        resultado.processados,
        resultado.salvo_drive,
        resultado.revisao,
        resultado.erros,
        resultado.notificados,
    )
    return resultado

def rotina_de_atualizacao_em_massa(dias=30, session=None, capturar_tudo=None):
    resultado = rotina_de_coleta_b3(
        dias=dias, session=session, capturar_tudo=capturar_tudo
    )
    resultado.processamento = rotina_processar_pendentes()
    return resultado

def rotina_processar_acoes(ticker: str | None = None, documento_id: int | None = None,
                          limite: int = 20, prazo=None):
    """Esteira de IA dos documentos CVM pendentes, opcionalmente de um único ativo."""
    resultado = ResultadoProcessamento("PENDENTE_ACAO")
    ticker = str(ticker or "").strip().upper() or None
    session_fila = SessionDB()
    try:
        consulta = session_fila.query(DocumentosQualitativos.id).filter(
            DocumentosQualitativos.status_processamento == "PENDENTE_ACAO"
        )
        if documento_id is not None:
            consulta = consulta.filter(DocumentosQualitativos.id == documento_id)
        if ticker:
            consulta = consulta.join(Ativo).filter(Ativo.ticker == ticker)
        resultado.fila, pendentes_ids = _selecionar_lote_documental(consulta, limite)
        tipos_permitidos_acao = _tipos_permitidos("ACAO", session=session_fila)
    finally:
        session_fila.close()

    resultado.lote = len(pendentes_ids)
    logger.info("Fila PENDENTE_ACAO%s: %s documento(s), lote=%s", f" de {ticker}" if ticker else "", resultado.fila, resultado.lote)
    if not pendentes_ids:
        return resultado

    from modules.GoogleDriveManager import GoogleDriveManager

    drive_manager = GoogleDriveManager()

    print(f"⚙️ Processando {len(pendentes_ids)} documentos de AÇÕES na fila...")

    for doc_id in pendentes_ids:
        if prazo is not None and time.monotonic() >= prazo:
            break
        temp_filename = None
        # 2. 🟢 SESSÃO EXCLUSIVA POR AÇÃO
        session = SessionDB()
        notificacao = None
        try:
            doc_db = (session.query(DocumentosQualitativos)
                      .filter_by(id=doc_id, status_processamento=resultado.status_fila)
                      .with_for_update(skip_locked=True).first())
            if not doc_db:
                continue

            ticker = doc_db.ativo.ticker
            url_pdf = doc_db.url_pdf

            mes_pasta = (doc_db.data_referencia or doc_db.data_publicacao).strftime("%Y-%m")
            data_str = doc_db.data_publicacao.strftime("%Y-%m-%d") if doc_db.data_publicacao else "SEM_DATA"

            print(f"🔄 IA Lendo: {ticker} (Data: {data_str})...")

            pdf_bytes, erro_download, falha_temporaria = _baixar_pdf_cvm(url_pdf)
            if pdf_bytes is None:
                if falha_temporaria:
                    print(
                        "⚠️ CVM temporariamente indisponível; "
                        f"{ticker} continuará pendente: {erro_download}"
                    )
                    doc_db.data_atualizacao = datetime.now()
                    doc_db.log_erro = f"FONTE_CVM_TEMPORARIA: {erro_download}"[:500]
                    session.commit()
                    resultado.adiados += 1
                    resultado.registrar_item(
                        ticker=ticker,
                        tipo=doc_db.tipo_documento,
                        status="ADIADO_FONTE_CVM",
                    )
                    continue

                print(f"⚠️ Erro definitivo ao baixar PDF CVM: {erro_download}")
                doc_db.status_processamento = "ERRO_DOWNLOAD"
                doc_db.log_erro = str(erro_download or "ERRO_DOWNLOAD")[:500]
                session.commit()
                resultado.erros += 1
                resultado.processados += 1
                resultado.registrar_item(
                    ticker=ticker, tipo=doc_db.tipo_documento,
                    status=doc_db.status_processamento,
                )
                continue

            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
                temp_filename = f.name
                f.write(pdf_bytes)

            # Primeiras páginas de verdade, como na fila de FIIs.
            texto_pdf = _extrair_texto_paginas(
                pdf_bytes, max_paginas=PAGINAS_MAX_CLASSIFICACAO
            ).strip()

            try:
                nome_ia = classificar_documento_com_ia(
                    doc_db.tipo_documento, texto_pdf,
                    tipos_permitidos=tipos_permitidos_acao, classe="ACAO",
                )
            except IAIndisponivelError:
                resultado.erro = (
                    "IA indisponivel: nenhum provedor/modelo respondeu. "
                    "A fila foi pausada e os documentos pendentes foram preservados."
                )
                logger.warning(
                    "Fila PENDENTE_ACAO pausada por indisponibilidade de IA; "
                    "processados=%s pendentes=%s",
                    resultado.processados,
                    max(0, resultado.fila - resultado.processados),
                )
                session.rollback()
                break

            # Corrige a tupla de retorno caso a IA das ações não retorne a confiança
            if isinstance(nome_ia, tuple):
                nome_ia = nome_ia[0]

            # Tipo oficial específico e permitido nunca é sobrescrito pela
            # leitura da IA (mesmo desenho da fila de FIIs).
            oficial_acao = normalizar_tipo_documento(doc_db.tipo_documento, "ACAO")
            if (
                oficial_acao
                and oficial_acao != "Outros"
                and not e_tipo_generico(doc_db.tipo_documento)
                and oficial_acao in tipos_permitidos_acao
            ):
                nome_ia = oficial_acao

            nome_limpo = "".join([c for c in str(nome_ia).title() if c.isalnum() or c in (' ', '_', '-')]).strip()

            if len(nome_limpo) < 3: 
                nome_limpo = "".join([c for c in str(doc_db.tipo_documento).title() if c.isalnum() or c in (' ', '_', '-')]).strip()
                if len(nome_limpo) < 3: nome_limpo = "Documento_Acao"

            if not texto_pdf:
                file_id, link_gerado = drive_manager.upload_pdf_revisao(
                    caminho_arquivo=temp_filename,
                    documento_id=doc_id,
                    nome_arquivo=_nome_revisao(
                        ticker, nome_limpo, data_str, doc_db.id
                    ),
                )
                if file_id:
                    doc_db.status_processamento = "AGUARDANDO_REVISAO"
                    _vincular_pdf(session, doc_db, drive_manager, link_gerado)
                    print(f"🚧 {ticker} enviado para revisão manual.")
                else:
                    doc_db.status_processamento = "ERRO_DRIVE"
                    resultado.erros += 1
            else:
                link_gerado = drive_manager.upload_pdf_organizado(
                    caminho_arquivo=temp_filename,
                    documento_id=doc_id,
                    nome_arquivo=f"{nome_limpo}_{data_str}.pdf",
                    ticker=ticker,
                    mes_ref=mes_pasta,
                    tipo_ativo="ACAO" 
                )

                if link_gerado:
                    _vincular_pdf(session, doc_db, drive_manager, link_gerado)
                    doc_db.tipo_documento = nome_limpo
                    doc_db.status_processamento = "SALVO_DRIVE"
                    print(f"✅ Sucesso: Drive Atualizado -> {nome_limpo}")

                    if "gerencial" in nome_limpo.lower() or "fato" in nome_limpo.lower() or "release" in nome_limpo.lower():
                        print(f"🧠 Sugando texto profundo do PDF para a IA...")
                        try:
                            with open(temp_filename, "rb") as arquivo_pdf:
                                doc_db.texto_extraido = extrair_texto_rag(arquivo_pdf.read())
                            if not doc_db.texto_extraido:
                                doc_db.texto_extraido = _compactar_texto_rag(texto_pdf)
                        except Exception as e:
                            print(f"⚠️ Erro ao extrair RAG ({type(e).__name__}). Plano B...")
                            doc_db.texto_extraido = _compactar_texto_rag(texto_pdf)
                    else:
                        doc_db.texto_extraido = None
                    notificacao = {
                        "ativo_id": doc_db.ativo_id,
                        "ticker": ticker,
                        "nome_doc": nome_limpo,
                        "data_publicacao": doc_db.data_publicacao,
                        "url_pdf": link_gerado,
                    }
                else:
                    doc_db.status_processamento = "ERRO_DRIVE"
                    resultado.erros += 1

            # 3. 💾 SALVA O PROGRESSO
            session.commit()
            resultado.salvo_drive += int(doc_db.status_processamento == "SALVO_DRIVE")
            resultado.revisao += int(doc_db.status_processamento == "AGUARDANDO_REVISAO")
            resultado.processados += 1
            resultado.registrar_item(
                ticker=ticker, tipo=doc_db.tipo_documento,
                status=doc_db.status_processamento,
            )
            if notificacao:
                resultado.notificados += notificar_documento_disponivel(**notificacao)
            time.sleep(3) 
            
        except Exception as e:
            print(f"❌ Erro crítico na ação {doc_id}: {e}")
            session.rollback()
            resultado.erros += 1
            try:
                pendente = session.query(DocumentosQualitativos).filter_by(id=doc_id).first()
                if pendente and pendente.status_processamento == "PENDENTE_ACAO":
                    pendente.data_atualizacao = datetime.now()
                    pendente.log_erro = type(e).__name__
                    session.commit()
            except Exception:
                session.rollback()
        finally:
            session.close()
            if temp_filename:
                try:
                    os.remove(temp_filename)
                except OSError:
                    logger.warning("Não foi possível limpar o temporário %s", doc_id)
    logger.info(
        "Fila PENDENTE_ACAO encerrada: processados=%s salvo_drive=%s revisao=%s erros=%s notificados=%s",
        resultado.processados,
        resultado.salvo_drive,
        resultado.revisao,
        resultado.erros,
        resultado.notificados,
    )
    return resultado


LIMITE_RECLASSIFICACAO = 3
MAX_LOTES_RECLASSIFICACAO = 40
TAMANHO_MAX_PDF_CLASSIFICACAO = 4_000_000
TEXTO_MAX_CLASSIFICACAO = 12_000
PAGINAS_MAX_CLASSIFICACAO = 12
TAMANHO_MAX_PDF_RAG = 8_000_000
TEXTO_MAX_RAG = 15000
PAGINAS_MAX_RAG = 80
_TIPOS_RAG = ("gerencial", "fato", "release", "apresenta", "informe")


def _eh_pdf(conteudo):
    return bool(conteudo) and conteudo.lstrip().startswith(b"%PDF")


def _juntar_paginas(partes, limite=None):
    teto = TEXTO_MAX_CLASSIFICACAO if limite is None else int(limite)
    return "\n".join(partes).strip()[:teto]


def _extrair_texto_pypdf2(pdf_bytes, max_paginas, pagina_inicial, limite_chars=None):
    import io
    import PyPDF2

    teto_chars = TEXTO_MAX_CLASSIFICACAO if limite_chars is None else int(limite_chars)
    reader = PyPDF2.PdfReader(io.BytesIO(pdf_bytes))
    if not reader.pages:
        return ""
    inicio = max(0, int(pagina_inicial or 0))
    teto = min(len(reader.pages), inicio + max(1, int(max_paginas or 1)))
    partes = []
    tamanho = 0
    for i in range(inicio, teto):
        trecho = (reader.pages[i].extract_text() or "").strip()
        if not trecho:
            continue
        partes.append(trecho)
        tamanho += len(trecho)
        if tamanho >= teto_chars:
            break
    return _juntar_paginas(partes, limite=teto_chars)


def _extrair_texto_fitz(pdf_bytes, max_paginas, pagina_inicial, limite_chars=None):
    import fitz

    teto_chars = TEXTO_MAX_CLASSIFICACAO if limite_chars is None else int(limite_chars)
    documento = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        inicio = max(0, int(pagina_inicial or 0))
        teto = min(len(documento), inicio + max(1, int(max_paginas or 1)))
        partes = []
        tamanho = 0
        for i in range(inicio, teto):
            trecho = (documento.load_page(i).get_text("text") or "").strip()
            if not trecho:
                continue
            partes.append(trecho)
            tamanho += len(trecho)
            if tamanho >= teto_chars:
                break
        return _juntar_paginas(partes, limite=teto_chars)
    finally:
        documento.close()


def _extrair_texto_paginas(
    pdf_bytes,
    max_paginas=PAGINAS_MAX_CLASSIFICACAO,
    pagina_inicial=0,
    limite_chars=None,
):
    if not pdf_bytes:
        return ""
    try:
        texto = _extrair_texto_pypdf2(
            pdf_bytes, max_paginas, pagina_inicial, limite_chars=limite_chars
        )
        if texto:
            return texto
    except Exception:
        pass
    try:
        return _extrair_texto_fitz(
            pdf_bytes, max_paginas, pagina_inicial, limite_chars=limite_chars
        )
    except Exception:
        return ""


def _compactar_texto_rag(texto, limite=None):
    """Compacta no teto sem cortar o meio (item 75).

    Delega para ``services.extracao_texto_pdf.compactar_texto_gerencial``:
    início + fim + janelas ancoradas em palavras-chave (WAULT, vacância,
    inquilinos, alavancagem, rendimento). Se a importação falhar, cai no
    comportamento antigo (início + fim + janela de rendimento).
    """
    teto = TEXTO_MAX_RAG if limite is None else int(limite)
    try:
        from services.extracao_texto_pdf import compactar_texto_gerencial

        return compactar_texto_gerencial(texto, limite=teto)
    except Exception:
        logger.debug(
            "Falha na compactação por palavras-chave; usando plano B",
            exc_info=True,
        )
    bruto = " ".join(str(texto or "").split())
    if not bruto:
        return ""
    if len(bruto) <= teto:
        return bruto
    try:
        from modules.module_ia import _trecho_rendimento

        trecho = _trecho_rendimento(bruto, janela=700)
    except Exception:
        trecho = ""
    reserva = min(len(trecho) + 80, 900) if trecho else 0
    resto = max(teto - reserva - 20, 1000)
    cabeca = resto // 2
    cauda = resto - cabeca
    inicio = bruto[:cabeca].rstrip()
    fim = bruto[-cauda:].lstrip()
    partes = [inicio]
    if trecho and trecho not in inicio and trecho not in fim:
        partes.append("Trecho de rendimento/dividendo:\n" + trecho)
    partes.append(fim)
    return "\n\n[...]\n\n".join(partes)[:teto]


def extrair_texto_rag(pdf_bytes, estatisticas=None):
    """Texto para analise: PDF inteiro compactado (inicio, fim e DY).

    Usa a extração híbrida (item 75): camada de texto + OCR nas páginas
    de imagem. Sem o Tesseract, degrada para a camada de texto. Se a
    extração híbrida falhar, cai no caminho antigo (``_extrair_texto_paginas``).
    ``estatisticas`` (dict, opcional) recebe paginas/paginas_ocr.
    """
    try:
        from services.extracao_texto_pdf import extrair_texto_pdf_completo

        bruto, stats = extrair_texto_pdf_completo(
            pdf_bytes,
            max_paginas=PAGINAS_MAX_RAG,
            limite_chars=400_000,
        )
        if isinstance(estatisticas, dict):
            estatisticas.update(stats)
        if bruto:
            return _compactar_texto_rag(bruto)
    except Exception:
        logger.debug(
            "Falha na extração híbrida; usando caminho antigo",
            exc_info=True,
        )
    bruto = _extrair_texto_paginas(
        pdf_bytes,
        max_paginas=PAGINAS_MAX_RAG,
        pagina_inicial=0,
        limite_chars=400_000,
    )
    return _compactar_texto_rag(bruto)


def _eh_doc_rag(doc):
    nome = str(getattr(doc, "tipo_documento", "") or "").lower()
    return any(trecho in nome for trecho in _TIPOS_RAG)


def _prioridade_rag(doc):
    nome = str(getattr(doc, "tipo_documento", "") or "").lower()
    if "gerencial" in nome:
        return 0
    if "fato" in nome:
        return 1
    if "release" in nome:
        return 2
    if "apresenta" in nome:
        return 3
    if "informe" in nome:
        return 4
    return 9


def _obter_pdf_rag(doc, drive_manager=None):
    """PDF para RAG: Drive (shared drive) primeiro; HTTP so se nao houver file_id."""
    file_id = _file_id_drive(getattr(doc, "url_pdf", None))
    if file_id:
        try:
            drive = drive_manager
            if drive is None:
                from modules.GoogleDriveManager import GoogleDriveManager

                drive = GoogleDriveManager()
            pdf = drive.baixar_arquivo(file_id, max_bytes=TAMANHO_MAX_PDF_RAG)
            if _eh_pdf(pdf):
                return pdf
        except Exception:
            logger.debug("Falha ao baixar PDF RAG do Drive", exc_info=True)
        return None
    url = str(getattr(doc, "url_pdf", "") or "").strip()
    if origem_permitida(url):
        return _baixar_pdf_cvm(url, tentativas=1, timeout=30)[0]
    return None


def _texto_rag_incompleto(doc):
    texto = (getattr(doc, "texto_extraido", None) or "").strip()
    if "[...]" in texto:
        return False
    return len(texto) <= TEXTO_MAX_CLASSIFICACAO


def _preencher_texto_rag(doc, drive_manager=None):
    """Texto completo (inicio + fim + DY) so para gerencial/fato/informe."""
    if not _eh_doc_rag(doc) or not _texto_rag_incompleto(doc):
        return False
    try:
        pdf = _obter_pdf_rag(doc, drive_manager=drive_manager)
        texto = extrair_texto_rag(pdf) if pdf else ""
        if texto:
            doc.texto_extraido = texto
            return True
    except Exception:
        logger.debug(
            "Falha ao extrair texto RAG do doc %s",
            getattr(doc, "id", None),
            exc_info=True,
        )
    return False


def alimentar_textos_pendentes(session=None, drive_manager=None, limite=None):
    """Preenche ``texto_extraido`` de PDFs antigos (inicio + fim + DY).

    Pega docs sem texto e os classificados na mao/IA que so tem o trecho
    curto da classificacao (<= ``TEXTO_MAX_CLASSIFICACAO``). Prioridade:
    Relatorio Gerencial, depois Fato Relevante.
    """
    from sqlalchemy import or_, func

    resumo = {"examinados": 0, "lidos": 0, "ignorados": 0, "erros": 0}
    session_propria = session is None
    if session_propria:
        session = SessionDB()
    try:
        consulta = session.query(DocumentosQualitativos).filter(
            DocumentosQualitativos.url_pdf != None,
            or_(
                DocumentosQualitativos.texto_extraido == None,
                DocumentosQualitativos.texto_extraido == "",
                func.length(DocumentosQualitativos.texto_extraido)
                <= TEXTO_MAX_CLASSIFICACAO,
            ),
        )
        # Guarda apenas IDs: a auditoria/limpeza pode remover uma linha enquanto
        # a tarefa está em segundo plano. Recarregamos cada documento antes de usar.
        ids = [doc_id for (doc_id,) in consulta.with_entities(DocumentosQualitativos.id).all()]
        docs = []
        for doc_id in ids:
            doc = session.query(DocumentosQualitativos).filter_by(id=doc_id).first()
            if doc is not None:
                docs.append(doc)
        docs.sort(key=_prioridade_rag)
        if limite:
            docs = docs[: int(limite)]
        resumo["examinados"] = len(docs)
        for doc in docs:
            if not _eh_doc_rag(doc):
                resumo["ignorados"] += 1
                continue
            try:
                if _preencher_texto_rag(doc, drive_manager=drive_manager):
                    resumo["lidos"] += 1
                    session.commit()
                else:
                    resumo["erros"] += 1
            except Exception:
                session.rollback()
                resumo["erros"] += 1
                logger.debug("Falha ao alimentar texto do doc %s", getattr(doc, "id", None), exc_info=True)
        return resumo
    finally:
        if session_propria:
            session.close()


def mensagem_alimentacao_ia(resumo):
    dados = resumo or {}
    lidos = int(dados.get("lidos", 0) or 0)
    prefixo = (
        "Alimentacao de IA concluida."
        if lidos
        else "Alimentacao de IA: nenhum texto extraido."
    )
    return (
        f"{prefixo}\n"
        f"PDFs sem texto: {int(dados.get('examinados', 0) or 0)}\n"
        f"Textos extraidos: {lidos}\n"
        f"Ignorados (nao sao relatorios): {int(dados.get('ignorados', 0) or 0)}\n"
        f"Falhas (link quebrado/scan): {int(dados.get('erros', 0) or 0)}"
    )


def _baixar_pdf_fnet(doc, downloader=None):
    id_doc = str(getattr(doc, "id_b3", None) or "").strip()
    if not id_doc:
        return None
    try:
        b3 = downloader or FnetDownloader()
        return b3.baixar_pdf(id_doc, max_bytes=TAMANHO_MAX_PDF_CLASSIFICACAO)
    except Exception:
        return None


def _baixar_pdf_drive(doc, drive_manager=None):
    file_id = _file_id_drive(getattr(doc, "url_pdf", None))
    if not file_id:
        return None
    try:
        drive = drive_manager
        if drive is None:
            from modules.GoogleDriveManager import GoogleDriveManager

            drive = GoogleDriveManager()
        return drive.baixar_arquivo(file_id, max_bytes=TAMANHO_MAX_PDF_CLASSIFICACAO)
    except Exception:
        return None


def _obter_pdf_classificacao(doc, downloader=None, drive_manager=None):
    tem_fnet = bool(str(getattr(doc, "id_b3", None) or "").strip())
    tem_drive = bool(_file_id_drive(getattr(doc, "url_pdf", None)))
    if not tem_fnet and not tem_drive:
        return None, "sem_fonte"
    lixo = None
    if tem_drive:
        pdf = _baixar_pdf_drive(doc, drive_manager=drive_manager)
        if _eh_pdf(pdf):
            return pdf, None
        lixo = pdf
    if tem_fnet:
        pdf = _baixar_pdf_fnet(doc, downloader=downloader)
        if _eh_pdf(pdf):
            return pdf, None
        lixo = lixo or pdf
    if lixo:
        return None, "corrompido"
    return None, "falha_download"


def _texto_para_classificacao(
    doc, downloader=None, pagina_inicial=0, drive_manager=None
):
    texto = (getattr(doc, "texto_extraido", None) or "").strip()
    if texto and int(pagina_inicial or 0) <= 0:
        return texto[:TEXTO_MAX_CLASSIFICACAO]
    pdf_bytes, _motivo = _obter_pdf_classificacao(
        doc, downloader=downloader, drive_manager=drive_manager
    )
    paginas = 2 if int(pagina_inicial or 0) > 0 else PAGINAS_MAX_CLASSIFICACAO
    return _extrair_texto_paginas(
        pdf_bytes, max_paginas=paginas, pagina_inicial=pagina_inicial
    )


def _ja_tem_dupla_checagem(doc):
    bruto = getattr(doc, "resumo_ia", None)
    if not bruto:
        return False
    try:
        dados = json.loads(bruto)
    except (TypeError, ValueError):
        return False
    c1 = dados.get("checagem_1") or {}
    c2 = dados.get("checagem_2") or {}
    return bool(c1.get("tipo") and c2.get("tipo") and c1.get("provedor") and c2.get("provedor"))


def _precisa_reclassificar(doc):
    from pipeline_dados.tipos_documento import (
        e_tipo_generico,
        normalizar_tipo_documento,
    )

    oficial = normalizar_tipo_documento(doc.tipo_documento, "FII")
    if oficial and oficial != doc.tipo_documento:
        return True
    if _ja_tem_dupla_checagem(doc):
        return False
    return (
        doc.status_processamento == "AGUARDANDO_REVISAO"
        or e_tipo_generico(doc.tipo_documento)
        or oficial is None
    )


def _ticker_doc(doc):
    ativo = getattr(doc, "ativo", None)
    ticker = getattr(ativo, "ticker", None) if ativo is not None else None
    return str(ticker or "").strip().upper() or "?"


def _tipo_ativo_doc(doc):
    ativo = getattr(doc, "ativo", None)
    tipo = getattr(ativo, "tipo", None) if ativo is not None else None
    valor = getattr(tipo, "value", tipo)
    return "ACAO" if str(valor or "").strip().upper() == "ACAO" else "FII"


def _file_id_drive(url):
    match = re.search(r"/d/([a-zA-Z0-9_-]+)", str(url or ""))
    return match.group(1) if match else None


def _mes_ref_do_doc(doc):
    bruto = str(getattr(doc, "assunto", None) or "").strip().split(" ")[0]
    bruto = bruto.replace("/", "-")
    partes = bruto.split("-")
    if len(partes) == 3:
        if len(partes[0]) == 4:
            return f"{partes[0]}-{partes[1].zfill(2)}"
        if len(partes[2]) == 4:
            return f"{partes[2]}-{partes[1].zfill(2)}"
    data = getattr(doc, "data_publicacao", None)
    if data is not None:
        try:
            return data.strftime("%Y-%m")
        except Exception:
            pass
    return datetime.now().strftime("%Y-%m")


def _data_nome_arquivo(doc):
    assunto = str(getattr(doc, "assunto", None) or "").strip().split(" ")[0]
    assunto = assunto.replace("/", "-")
    if assunto:
        return assunto
    data = getattr(doc, "data_publicacao", None)
    if data is not None:
        try:
            return data.strftime("%d-%m-%Y")
        except Exception:
            pass
    return "Doc"


def _nome_arquivo_drive(tipo, doc):
    nome = str(tipo or "Outros").replace(" ", "_").replace("/", "-")
    sufixo = f"_{doc.id_b3}" if getattr(doc, "id_b3", None) else ""
    return f"{nome}_{_data_nome_arquivo(doc)}{sufixo}.pdf"


def _organizar_identificado_no_drive(doc, tipo, drive_manager=None):
    file_id = _file_id_drive(getattr(doc, "url_pdf", None))
    if not file_id:
        return None
    ticker = _ticker_doc(doc)
    if ticker == "?":
        return None
    try:
        drive = drive_manager
        if drive is None:
            from modules.GoogleDriveManager import GoogleDriveManager

            drive = GoogleDriveManager()
        return drive.mover_arquivo_da_revisao_por_id(
            file_id=file_id,
            ticker=ticker,
            mes_ref=_mes_ref_do_doc(doc),
            novo_nome=_nome_arquivo_drive(tipo, doc),
            tipo_ativo=_tipo_ativo_doc(doc),
        )
    except Exception:
        logger.warning(
            "Falha ao organizar doc %s no Drive", getattr(doc, "id", None), exc_info=True
        )
        return None


def _confirmar_identificacao(doc, tipo, resumo, ticker, drive_manager=None):
    doc.tipo_documento = tipo
    doc.resumo_ia = _mesclar_resumo_ia(
        doc.resumo_ia,
        remover=("checagem_1", "checagem_2", "acordo"),
    )
    if doc.status_processamento == "AGUARDANDO_REVISAO":
        doc.status_processamento = "SALVO_DRIVE"
    link = _organizar_identificado_no_drive(doc, tipo, drive_manager=drive_manager)
    if link:
        doc.url_pdf = link
        doc.status_processamento = "SALVO_DRIVE"
        resumo["drive"] = int(resumo.get("drive", 0) or 0) + 1
    _preencher_texto_rag(doc, drive_manager=drive_manager)
    resumo["classificados"] += 1
    _registrar_fundo(resumo, ticker, "identificados", tipo=tipo)
    return doc


def confirmar_classificacao_manual(doc, tipo, drive_manager=None):
    """Classificação humana: organiza revisão ou baixa a origem FNET para o Drive.

    Um PENDENTE FNET ainda só tem ``id_b3``. Antes este caso alterava somente
    o Neon, criando uma falsa impressão de que o PDF estava salvo. Agora a
    confirmação só é efetivada quando o arquivo entra no Drive.
    """
    link = _organizar_identificado_no_drive(doc, tipo, drive_manager=drive_manager)
    if not link and str(getattr(doc, "id_b3", None) or "").strip():
        pdf = _baixar_pdf_fnet(doc)
        ticker = _ticker_doc(doc)
        if _eh_pdf(pdf) and ticker != "?":
            caminho_temporario = None
            try:
                with tempfile.NamedTemporaryFile(prefix=f"manual_{ticker}_", suffix=".pdf", delete=False) as arquivo:
                    arquivo.write(pdf)
                    caminho_temporario = arquivo.name
                drive = drive_manager
                if drive is None:
                    from modules.GoogleDriveManager import GoogleDriveManager
                    drive = GoogleDriveManager()
                link = drive.upload_pdf_organizado(
                    caminho_arquivo=caminho_temporario,
                    nome_arquivo=_nome_arquivo_drive(tipo, doc),
                    ticker=ticker,
                    mes_ref=_mes_ref_do_doc(doc),
                    tipo_ativo=_tipo_ativo_doc(doc),
                )
            except Exception:
                logger.warning("Falha ao salvar manualmente o doc %s no Drive", getattr(doc, "id", None), exc_info=True)
                link = None
            finally:
                if caminho_temporario and os.path.exists(caminho_temporario):
                    os.remove(caminho_temporario)
    if link:
        doc.tipo_documento = tipo
        doc.resumo_ia = _mesclar_resumo_ia(
            doc.resumo_ia,
            remover=("checagem_1", "checagem_2", "acordo"),
        )
        doc.url_pdf = link
        doc.status_processamento = "SALVO_DRIVE"
        _preencher_texto_rag(doc, drive_manager=drive_manager)
    return link


def _marcar_descartado(doc, resumo, ticker, motivo):
    doc.status_processamento = "ERRO_DOWNLOAD"
    doc.resumo_ia = _mesclar_resumo_ia(
        doc.resumo_ia,
        remover=("checagem_1", "checagem_2", "acordo"),
    )
    resumo["descartados"] = int(resumo.get("descartados", 0) or 0) + 1
    _registrar_fundo(resumo, ticker, "descartados")
    logger.info(
        "Doc %s retirado da revisao (%s)", getattr(doc, "id", None), motivo
    )
    return doc


def _fundo_vazio():
    return {
        "examinados": 0,
        "identificados": 0,
        "revisao": 0,
        "sem_texto": 0,
        "erros": 0,
        "descartados": 0,
        "tipos": {},
    }


def _registrar_fundo(resumo, ticker, campo, tipo=None):
    fundo = resumo.setdefault("por_fundo", {}).setdefault(ticker, _fundo_vazio())
    fundo["examinados"] += 1
    if campo and campo != "examinados":
        fundo[campo] = int(fundo.get(campo, 0) or 0) + 1
    if tipo:
        tipos = fundo.setdefault("tipos", {})
        tipos[tipo] = int(tipos.get(tipo, 0) or 0) + 1
    return fundo


def _resumo_lote_vazio():
    return {
        "fila": 0,
        "classificados": 0,
        "revisao": 0,
        "sem_texto": 0,
        "erros": 0,
        "drive": 0,
        "descartados": 0,
        "ia_indisponivel": False,
        "ids": [],
        "lotes": 0,
        "por_fundo": {},
    }


def reclassificar_documentos_genericos(
    limite=LIMITE_RECLASSIFICACAO,
    downloader=None,
    excluir_ids=None,
    somente_sem_texto=False,
    pagina_inicial=0,
    drive_manager=None,
):
    """Duas checagens da IA nos docs genericos/incertos, sem inventar nomes.

    Aliases conhecidos (Ago, Age, Aviso Ao Mercado) sao mapeados ao catalogo
    sem IA, somente se o tipo estiver permitido na regra do usuário. O
    restante so atualiza ``tipo_documento`` se as leituras concordarem num
    tipo permitido e a confianca for >= 90; tipo oficial específico e
    permitido nunca é sobrescrito. Ao identificar, renomeia e move no
    Drive pela data de ``assunto``.
    """
    limite = max(1, min(int(limite or LIMITE_RECLASSIFICACAO), 5))
    ignorados = {int(i) for i in (excluir_ids or []) if i is not None}
    resumo = _resumo_lote_vazio()
    session = SessionDB()
    try:
        tipos_permitidos = _tipos_permitidos("FII", session=session)
        candidatos = (
            session.query(DocumentosQualitativos)
            .filter(
                DocumentosQualitativos.status_processamento.in_(
                    ("AGUARDANDO_REVISAO", "PENDENTE", "SALVO_DRIVE", "SALVO")
                )
            )
            .order_by(DocumentosQualitativos.data_publicacao.desc())
            .limit(120)
            .all()
        )
        escolhidos = []
        for doc in candidatos:
            if doc.id in ignorados:
                continue
            if somente_sem_texto and (doc.texto_extraido or "").strip():
                continue
            if _precisa_reclassificar(doc):
                escolhidos.append(doc)
            if len(escolhidos) >= limite:
                break
        resumo["fila"] = len(escolhidos)
        if not escolhidos:
            return resumo

        for doc in escolhidos:
            resumo["ids"].append(doc.id)
            ticker = _ticker_doc(doc)
            alias = normalizar_tipo_documento(doc.tipo_documento, "FII")
            if alias and alias != doc.tipo_documento and alias in tipos_permitidos:
                _confirmar_identificacao(
                    doc, alias, resumo, ticker, drive_manager=drive_manager
                )
                continue
            texto = ""
            if int(pagina_inicial or 0) <= 0:
                texto = (doc.texto_extraido or "").strip()[:TEXTO_MAX_CLASSIFICACAO]
            if not texto:
                pdf_bytes, motivo = _obter_pdf_classificacao(
                    doc, downloader=downloader, drive_manager=drive_manager
                )
                if motivo:
                    _marcar_descartado(doc, resumo, ticker, motivo)
                    continue
                paginas = (
                    2 if int(pagina_inicial or 0) > 0 else PAGINAS_MAX_CLASSIFICACAO
                )
                texto = _extrair_texto_paginas(
                    pdf_bytes, max_paginas=paginas, pagina_inicial=pagina_inicial
                )
            if texto and not (doc.texto_extraido or "").strip():
                doc.texto_extraido = texto[:TEXTO_MAX_CLASSIFICACAO]
            if not texto:
                resumo["sem_texto"] += 1
                doc.status_processamento = "AGUARDANDO_REVISAO"
                _registrar_fundo(resumo, ticker, "sem_texto")
                continue
            try:
                detalhes = _dupla_checagem_fii(
                    doc.tipo_documento, texto,
                    tipos_permitidos=tipos_permitidos,
                )
            except IAIndisponivelError:
                resumo["ia_indisponivel"] = True
                resumo["erros"] += 1
                _registrar_fundo(resumo, ticker, "erros")
                break
            except Exception:
                logger.warning("Falha na dupla checagem do doc %s", doc.id, exc_info=True)
                resumo["erros"] += 1
                _registrar_fundo(resumo, ticker, "erros")
                continue
            acao, tipo_final, _motivo = _decidir_tipo_documento(
                detalhes, doc.tipo_documento, tipos_permitidos, limiar=90
            )
            if acao == "salvar":
                _confirmar_identificacao(
                    doc, tipo_final, resumo, ticker, drive_manager=drive_manager
                )
            else:
                doc.status_processamento = "AGUARDANDO_REVISAO"
                doc.resumo_ia = _resumo_dupla_checagem(
                    detalhes, doc.resumo_ia
                )
                resumo["revisao"] += 1
                _registrar_fundo(resumo, ticker, "revisao")
        session.commit()
        resumo["lotes"] = 1
        return resumo
    except Exception:
        session.rollback()
        logger.warning("Falha ao reclassificar documentos genericos", exc_info=True)
        resumo["erros"] += 1
        return resumo
    finally:
        session.close()


def _somar_resumo(total, lote):
    for chave in (
        "fila",
        "classificados",
        "revisao",
        "sem_texto",
        "erros",
        "drive",
        "descartados",
    ):
        total[chave] = int(total.get(chave, 0) or 0) + int(lote.get(chave, 0) or 0)
    total["ia_indisponivel"] = bool(total.get("ia_indisponivel") or lote.get("ia_indisponivel"))
    total.setdefault("ids", [])
    total["ids"].extend(lote.get("ids") or [])
    total["lotes"] = int(total.get("lotes", 0) or 0) + 1
    destinos = total.setdefault("por_fundo", {})
    for ticker, dados in (lote.get("por_fundo") or {}).items():
        dest = destinos.setdefault(ticker, _fundo_vazio())
        for chave in (
            "examinados",
            "identificados",
            "revisao",
            "sem_texto",
            "erros",
            "descartados",
        ):
            dest[chave] = int(dest.get(chave, 0) or 0) + int(
                (dados or {}).get(chave, 0) or 0
            )
        tipos_dest = dest.setdefault("tipos", {})
        for nome, qtd in ((dados or {}).get("tipos") or {}).items():
            tipos_dest[nome] = int(tipos_dest.get(nome, 0) or 0) + int(qtd or 0)
    return total


def reclassificar_documentos_genericos_em_lotes(
    limite=LIMITE_RECLASSIFICACAO,
    max_lotes=MAX_LOTES_RECLASSIFICACAO,
    downloader=None,
    on_lote=None,
    somente_sem_texto=False,
    pagina_inicial=0,
    drive_manager=None,
):
    """Um clique: esvazia a fila em fatias de ``limite`` docs, sem repetir ids."""
    total = _resumo_lote_vazio()
    vistos = set()
    teto = max(1, min(int(max_lotes or MAX_LOTES_RECLASSIFICACAO), 80))
    for _ in range(teto):
        lote = reclassificar_documentos_genericos(
            limite=limite,
            downloader=downloader,
            excluir_ids=vistos,
            somente_sem_texto=somente_sem_texto,
            pagina_inicial=pagina_inicial,
            drive_manager=drive_manager,
        )
        ids = [i for i in (lote.get("ids") or []) if i is not None]
        if lote.get("fila", 0) == 0 and not ids:
            break
        vistos.update(ids)
        _somar_resumo(total, lote)
        if on_lote:
            on_lote(dict(total), dict(lote))
        if lote.get("ia_indisponivel"):
            break
        if lote.get("fila", 0) < max(1, int(limite or LIMITE_RECLASSIFICACAO)):
            break
        if not ids:
            break
    return total


def _data_chave_doc(doc):
    """Data usada para detectar duplicata (assunto, senao publicacao)."""
    bruto = str(getattr(doc, "assunto", None) or "").strip().split(" ")[0]
    bruto = bruto.replace("/", "-")
    partes = bruto.split("-")
    if len(partes) == 3:
        if len(partes[0]) == 4:
            return (
                f"{partes[0]}-{partes[1].zfill(2)}-{partes[2].zfill(2)}"
            )
        if len(partes[2]) == 4:
            return (
                f"{partes[2]}-{partes[1].zfill(2)}-{partes[0].zfill(2)}"
            )
    data = getattr(doc, "data_publicacao", None)
    if data is not None:
        try:
            return data.strftime("%Y-%m-%d")
        except Exception:
            pass
    return _mes_ref_do_doc(doc)


def _chave_duplicata_doc(doc):
    tipo = str(getattr(doc, "tipo_documento", "") or "").strip().casefold()
    try:
        from pipeline_dados.tipos_documento import normalizar_tipo_documento

        oficial = normalizar_tipo_documento(doc.tipo_documento, _tipo_ativo_doc(doc))
        if oficial:
            tipo = str(oficial).strip().casefold()
    except Exception:
        pass
    return (getattr(doc, "ativo_id", None), tipo, _data_chave_doc(doc))


def _melhor_duplicata(docs):
    def _nota(doc):
        texto = 1 if str(getattr(doc, "texto_extraido", "") or "").strip() else 0
        status = str(getattr(doc, "status_processamento", "") or "")
        salvo = 1 if "SALVO_DRIVE" in status.upper() else 0
        return (texto, salvo, int(getattr(doc, "id", 0) or 0))

    return max(docs, key=_nota)


def auditar_documentos_drive(session=None, drive_manager=None):
    """Remove duplicatas (mesmo ticker, tipo e mes) no Drive e no banco.

    Tambem apaga registros cujo PDF ja nao existe no Drive, para o botao
    deixar de apontar para um arquivo morto.
    """
    resumo = {
        "examinados": 0,
        "grupos_duplicados": 0,
        "duplicatas_drive": 0,
        "duplicatas_banco": 0,
        "pdfs_mortos": 0,
        "falhas": 0,
    }
    session_propria = session is None
    if session_propria:
        session = SessionDB()
    drive = drive_manager
    try:
        docs = (
            session.query(DocumentosQualitativos)
            .order_by(DocumentosQualitativos.id.asc())
            .all()
        )
        resumo["examinados"] = len(docs)
        if not docs:
            return resumo
        if drive is None:
            from modules.GoogleDriveManager import GoogleDriveManager

            drive = GoogleDriveManager()

        grupos = {}
        for doc in docs:
            grupos.setdefault(_chave_duplicata_doc(doc), []).append(doc)

        for _chave, itens in grupos.items():
            if len(itens) < 2:
                continue
            resumo["grupos_duplicados"] += 1
            keeper = _melhor_duplicata(itens)
            file_id_keeper = _file_id_drive(getattr(keeper, "url_pdf", None))
            for extra in itens:
                if extra is keeper or extra.id == keeper.id:
                    continue
                file_id = _file_id_drive(getattr(extra, "url_pdf", None))
                if file_id and file_id != file_id_keeper:
                    try:
                        if drive.deletar_arquivo(file_id):
                            resumo["duplicatas_drive"] += 1
                        else:
                            resumo["falhas"] += 1
                            continue
                    except Exception:
                        resumo["falhas"] += 1
                        logger.warning(
                            "Falha ao apagar duplicata %s no Drive",
                            extra.id,
                            exc_info=True,
                        )
                        continue
                try:
                    session.delete(extra)
                    resumo["duplicatas_banco"] += 1
                except Exception:
                    resumo["falhas"] += 1
                    logger.warning(
                        "Falha ao apagar duplicata %s no banco",
                        extra.id,
                        exc_info=True,
                    )

        vivos = (
            session.query(DocumentosQualitativos)
            .order_by(DocumentosQualitativos.id.asc())
            .all()
        )
        for doc in vivos:
            file_id = _file_id_drive(getattr(doc, "url_pdf", None))
            if not file_id:
                continue
            try:
                existe = drive.arquivo_existe(file_id)
            except Exception:
                resumo["falhas"] += 1
                continue
            if existe is None:
                resumo["falhas"] += 1
                logger.warning("Validação do Drive inconclusiva para documento %s", doc.id)
                continue
            if existe:
                continue
            try:
                session.delete(doc)
                resumo["pdfs_mortos"] += 1
            except Exception:
                resumo["falhas"] += 1

        session.commit()
        return resumo
    except Exception:
        session.rollback()
        resumo["falhas"] += 1
        logger.warning("Falha na auditoria do Drive", exc_info=True)
        return resumo
    finally:
        if session_propria:
            session.close()


def mensagem_auditoria_drive(resumo):
    dados = resumo or {}
    duplicatas = int(dados.get("duplicatas_banco", 0) or 0)
    drive = int(dados.get("duplicatas_drive", 0) or 0)
    mortos = int(dados.get("pdfs_mortos", 0) or 0)
    falhas = int(dados.get("falhas", 0) or 0)
    if duplicatas == 0 and mortos == 0 and falhas == 0:
        return (
            "Auditoria Drive: nenhuma duplicata nem PDF morto. "
            f"Documentos examinados: {int(dados.get('examinados', 0) or 0)}."
        )
    return (
        "Auditoria Drive concluida.\n"
        f"Documentos examinados: {int(dados.get('examinados', 0) or 0)}\n"
        f"Grupos com duplicata: {int(dados.get('grupos_duplicados', 0) or 0)}\n"
        f"Duplicatas apagadas no Drive: {drive}\n"
        f"Duplicatas apagadas no banco: {duplicatas}\n"
        f"PDFs mortos removidos do banco: {mortos}\n"
        f"Falhas: {falhas}"
    )

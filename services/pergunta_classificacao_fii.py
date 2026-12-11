"""Pergunta ao administrador para classificar FII sem evidência suficiente.

A rotina diária de taxonomia (services/taxonomia_fiis_automatica.py) tenta,
nesta ordem, bloqueio manual, documento oficial, catálogo verificado,
composição CVM e segmento de mandato. Quem continuar sem classificação não
é chutado: vira uma pergunta durável no Telegram, com botões Papel / Tijolo /
Híbrido / Fundo de Fundos (FOF).

Anti-duplicidade: a tabela ``perguntas_classificacao_fii`` (migration 0040)
guarda no máximo uma pergunta PENDENTE por ticker. Enquanto ela estiver
pendente, nenhuma rodada envia outra mensagem nem lembrete automático. Se o
envio falhar, a linha vira FALHA_ENVIO e a próxima rodada tenta de novo. Se
o FII for classificado por outra via, a pergunta é ENCERRADA sem efeito —
inclusive se o administrador clicar num botão antigo depois disso.

A resposta grava, na mesma transação do banco, a sobreposição manual
bloqueada (mesmo caminho da Central de Controle) e a evidência da decisão;
a planilha BD_FIIs (colunas B/C) é atualizada antes do commit, para uma
falha na planilha não deixar a pergunta respondida sem efeito visível.
"""
from __future__ import annotations

import json
import logging
import os

from modules.taxonomia_fiis import MACROS_FII, segmento_fii_canonico

logger = logging.getLogger("robo.pergunta_classificacao_fii")

PREFIXO_CALLBACK = "classfii_"

# código do botão -> (Tipo gravado, segmento padrão)
OPCOES_CLASSIFICACAO = {
    "papel": ("Papel", "CRI"),
    "tijolo": ("Tijolo", "Outros"),
    "hibrido": ("Híbrido", "Misto"),
    "fof": ("FOF", "Cotas de FIIs"),
}

_ROTULOS = {
    "papel": "📜 Papel",
    "tijolo": "🧱 Tijolo",
    "hibrido": "🧩 Híbrido",
    "fof": "🔄 Fundo de Fundos (FOF)",
}

_DESCONHECIDOS = {"", "N/D", "N/A", "NA", "-", "NAN", "NONE", "NULL"}


def _desconhecido(valor) -> bool:
    return str(valor or "").strip().upper() in _DESCONHECIDOS


def _session_factory_padrao():
    from atualizador_documentos import SessionDB

    return SessionDB


def _chat_administrador():
    import config

    return (
        os.environ.get("TELEGRAM_ADMIN_ID")
        or getattr(config, "TELEGRAM_ADMIN_ID", None)
        or os.environ.get("TELEGRAM_CHAT_ID")
        or getattr(config, "TELEGRAM_CHAT_ID", None)
    )


def segmento_para_resposta(codigo, contexto=None):
    """(Tipo, segmento) da escolha; segmento físico conhecido é preservado."""
    tipo, segmento_padrao = OPCOES_CLASSIFICACAO[codigo]
    contexto = contexto or {}
    if tipo == "Tijolo":
        for bruto in (
            contexto.get("segmento_conhecido"),
            contexto.get("segmento_atual"),
            contexto.get("segmento_fonte"),
            (contexto.get("sugestao_catalogo") or {}).get("segmento"),
        ):
            if _desconhecido(bruto):
                continue
            # segmento_fii_canonico com macro Tijolo cai em "Outros" para
            # segmento físico; com N/D ele devolve o segmento canônico.
            segmento = segmento_fii_canonico(bruto, "N/D")
            if segmento not in (
                    "N/D", "Multicategoria", "Outros", "CRI",
                    "Cotas de FIIs", "Misto"):
                return tipo, segmento
    return tipo, segmento_padrao


def montar_mensagem_pergunta(candidato):
    """Texto da pergunta só com o que se sabe; nada é inventado."""
    ticker = str(candidato.get("ticker") or "").strip().upper()
    linhas = [
        "❓ FII sem classificação",
        "",
        f"Ticker: {ticker}",
    ]
    nome = str(candidato.get("nome") or "").strip()
    if nome and nome.upper() != ticker:
        linhas.append(f"Nome: {nome}")
    tipo_atual = str(candidato.get("tipo_atual") or "").strip()
    segmento_atual = str(candidato.get("segmento_atual") or "").strip()
    if not _desconhecido(tipo_atual) or not _desconhecido(segmento_atual):
        linhas.append(
            "Na BD_FIIs hoje: "
            f"{tipo_atual or 'N/D'} / {segmento_atual or 'N/D'}"
        )
    elif candidato.get("fora_da_planilha"):
        linhas.append("Ele está no universo de ativos, mas fora da BD_FIIs.")
    segmento_fonte = str(candidato.get("segmento_fonte") or "").strip()
    if segmento_fonte and segmento_fonte != segmento_atual:
        linhas.append(f"Segmento de atuação na fonte: {segmento_fonte}")
    sugestao = candidato.get("sugestao_catalogo") or {}
    if sugestao.get("tipo"):
        linhas.append(
            "Catálogo verificado sugere: "
            f"{sugestao['tipo']} / {sugestao.get('segmento') or 'N/D'} "
            "(ainda não aplicado; confirme ou escolha outra opção)."
        )
    composicao = candidato.get("composicao") or {}
    percentuais = composicao.get("percentuais") or {}
    if percentuais:
        referencia = composicao.get("referencia") or "sem data"
        linhas.append(
            f"Composição CVM ({referencia}): "
            f"imóveis/SPE {percentuais.get('imoveis_spe', 0):.0%}, "
            f"papel {percentuais.get('papel', 0):.0%}, "
            f"cotas de FIIs {percentuais.get('cotas_fii', 0):.0%} "
            "do total investido — não prova o mandato sozinha."
        )
    elif candidato.get("composicao_indisponivel"):
        linhas.append("Composição CVM indisponível nesta rodada.")
    linhas.extend([
        "",
        "Como este FII deve ser classificado? Sua escolha fica bloqueada "
        "contra sobrescrita automática.",
    ])
    return "\n".join(linhas)


def montar_teclado_pergunta(pergunta_id):
    codigos = ("papel", "tijolo", "hibrido", "fof")
    botoes = [
        {"text": _ROTULOS[codigo],
         "callback_data": f"{PREFIXO_CALLBACK}{pergunta_id}_{codigo}"}
        for codigo in codigos
    ]
    return {"inline_keyboard": [botoes[:2], botoes[2:]]}


def enviar_pergunta_telegram(candidato, pergunta_id):
    """Envia a pergunta ao administrador; retorna message_id ou None.

    Nunca registra token/URL. Falha de rede ou recusa do Telegram devolve
    None para a linha virar FALHA_ENVIO e ser tentada na próxima rodada.
    """
    import config
    import requests

    chat_id = _chat_administrador()
    token = (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip()
    if not chat_id or not token:
        logger.warning("Pergunta de classificação não enviada: admin/token ausente.")
        return None
    payload = {
        "chat_id": chat_id,
        "text": montar_mensagem_pergunta(candidato),
        "reply_markup": json.dumps(montar_teclado_pergunta(pergunta_id)),
    }
    try:
        resposta = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json=payload,
            timeout=15,
        )
        if resposta.status_code != 200:
            logger.warning(
                "Telegram recusou pergunta de classificação (status %s).",
                resposta.status_code,
            )
            return None
        resultado = (resposta.json() or {}).get("result") or {}
        return resultado.get("message_id")
    except Exception as exc:
        logger.warning(
            "Falha ao enviar pergunta de classificação (%s).",
            type(exc).__name__,
        )
        return None



def listar_perguntas_pendentes(session_factory=None, limite=50):
    """Perguntas PENDENTE para a Central (bloco "Precisa de você").

    Somente leitura. Devolve id, ticker, contexto já desserializado e os
    ids da mensagem do Telegram (para encerrá-la se a decisão vier pela
    Central). Tabela ausente (migration 0040 não aplicada) devolve lista
    vazia: a Central não quebra por causa disso.
    """
    from sqlalchemy import text

    session_factory = session_factory or _session_factory_padrao()
    sessao = session_factory()
    try:
        linhas = sessao.execute(text("""
            SELECT id, ativo_id, ticker, contexto, chat_id, message_id,
                   criado_em, enviado_em
              FROM perguntas_classificacao_fii
             WHERE status = 'PENDENTE'
             ORDER BY criado_em ASC, id ASC
             LIMIT :limite
        """), {"limite": min(max(int(limite), 1), 200)}).mappings().all()
    except Exception as exc:
        sessao.rollback()
        logger.warning(
            "Perguntas de classificação indisponíveis para listar (%s).",
            type(exc).__name__,
        )
        return []
    finally:
        sessao.close()
    def _iso(valor):
        if not valor:
            return None
        return valor.isoformat() if hasattr(valor, "isoformat") else str(valor)

    perguntas = []
    for linha in linhas:
        contexto = linha["contexto"] or {}
        if isinstance(contexto, str):
            try:
                contexto = json.loads(contexto)
            except ValueError:
                contexto = {}
        perguntas.append({
            "id": linha["id"],
            "ativo_id": linha["ativo_id"],
            "ticker": str(linha["ticker"] or "").strip().upper(),
            "contexto": contexto if isinstance(contexto, dict) else {},
            "chat_id": linha["chat_id"],
            "message_id": linha["message_id"],
            "criado_em": _iso(linha["criado_em"]),
            "enviado_em": _iso(linha["enviado_em"]),
        })
    return perguntas


def encerrar_mensagem_pergunta(chat_id, message_id, texto):
    """Edita a pergunta no Telegram removendo os botões (best-effort).

    Usado quando a decisão vem pela Central: a mensagem antiga não deve
    continuar clicável. Falha aqui nunca desfaz a decisão já gravada —
    e, se o administrador clicar num botão antigo, a revalidação de
    estado em ``responder_pergunta_classificacao`` barra a sobrescrita.
    Nunca registra token/URL.
    """
    if not chat_id or not message_id:
        return False
    import config
    import requests

    token = (getattr(config, "TELEGRAM_BOT_TOKEN", None) or "").strip()
    if not token:
        return False
    try:
        resposta = requests.post(
            f"https://api.telegram.org/bot{token}/editMessageText",
            json={
                "chat_id": chat_id,
                "message_id": int(message_id),
                "text": texto,
                "reply_markup": json.dumps({"inline_keyboard": []}),
            },
            timeout=15,
        )
        return resposta.status_code == 200
    except Exception as exc:
        logger.warning(
            "Não foi possível encerrar a mensagem da pergunta (%s).",
            type(exc).__name__,
        )
        return False

def _contexto_candidato(candidato):
    chaves = (
        "nome", "tipo_atual", "segmento_atual", "segmento_fonte",
        "segmento_conhecido", "fora_da_planilha", "sugestao_catalogo",
        "composicao", "composicao_indisponivel",
    )
    return {chave: candidato.get(chave) for chave in chaves
            if candidato.get(chave) not in (None, "", False)}


def sincronizar_perguntas_classificacao(candidatos, enviar=None,
                                        session_factory=None,
                                        fechar_ausentes=True):
    """Cria/envia perguntas novas e encerra as que perderam o sentido.

    ``candidatos`` são os FIIs que continuam sem classificação depois da
    rotina. Candidato com ``adiada=True`` (ex.: composição CVM indisponível
    nesta rodada) mantém uma pergunta pendente existente, mas não gera uma
    nova. Sem lembrete automático para pergunta já enviada.
    """
    from sqlalchemy import bindparam, text

    enviar = enviar or enviar_pergunta_telegram
    session_factory = session_factory or _session_factory_padrao()
    candidatos = [
        dict(c, ticker=str(c.get("ticker") or "").strip().upper())
        for c in (candidatos or [])
        if str(c.get("ticker") or "").strip()
    ]
    tickers_candidatos = {c["ticker"] for c in candidatos}
    resultado = {
        "enviadas": [], "ja_pendentes": [], "adiadas": [],
        "falhas_envio": [], "encerradas": 0, "erro": None,
    }
    sessao = session_factory()
    try:
        if fechar_ausentes:
            if tickers_candidatos:
                fechamento = sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET status = 'ENCERRADA', encerrado_em = CURRENT_TIMESTAMP,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE status = 'PENDENTE'
                       AND upper(ticker) NOT IN :tickers
                """).bindparams(bindparam("tickers", expanding=True)),
                    {"tickers": sorted(tickers_candidatos)})
            else:
                fechamento = sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET status = 'ENCERRADA', encerrado_em = CURRENT_TIMESTAMP,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE status = 'PENDENTE'
                """))
            resultado["encerradas"] = int(fechamento.rowcount or 0)
        sessao.commit()
    except Exception as exc:
        sessao.rollback()
        logger.warning(
            "Perguntas de classificação indisponíveis (%s); rotina segue.",
            type(exc).__name__,
        )
        resultado["erro"] = type(exc).__name__
        return resultado
    finally:
        sessao.close()

    for candidato in candidatos:
        ticker = candidato["ticker"]
        if candidato.get("adiada"):
            resultado["adiadas"].append(ticker)
            continue
        contexto = _contexto_candidato(candidato)
        pergunta_id = None
        sessao = session_factory()
        try:
            existente = sessao.execute(text("""
                SELECT id, status FROM perguntas_classificacao_fii
                 WHERE upper(ticker) = :ticker
                   AND status IN ('PENDENTE', 'FALHA_ENVIO')
                 ORDER BY id DESC LIMIT 1
            """), {"ticker": ticker}).mappings().first()
            if existente and existente["status"] == "PENDENTE":
                sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET ativo_id = COALESCE(:ativo_id, ativo_id),
                           contexto = :contexto,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE id = :id
                """), {"id": existente["id"],
                       "ativo_id": candidato.get("ativo_id"),
                       "contexto": json.dumps(contexto, ensure_ascii=False)})
                sessao.commit()
                resultado["ja_pendentes"].append(ticker)
                continue
            if existente:  # FALHA_ENVIO: reivindica para tentar de novo.
                reivindicada = sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET status = 'PENDENTE', ativo_id = :ativo_id,
                           contexto = :contexto,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE id = :id AND status = 'FALHA_ENVIO'
                """), {"id": existente["id"],
                       "ativo_id": candidato.get("ativo_id"),
                       "contexto": json.dumps(contexto, ensure_ascii=False)})
                if reivindicada.rowcount:
                    pergunta_id = existente["id"]
            if pergunta_id is None:
                inserida = sessao.execute(text("""
                    INSERT INTO perguntas_classificacao_fii
                        (ativo_id, ticker, status, contexto)
                    VALUES (:ativo_id, :ticker, 'PENDENTE',
                            :contexto)
                    ON CONFLICT (upper(ticker)) WHERE status = 'PENDENTE'
                    DO NOTHING
                    RETURNING id
                """), {"ativo_id": candidato.get("ativo_id"),
                       "ticker": ticker,
                       "contexto": json.dumps(contexto, ensure_ascii=False)}
                ).mappings().first()
                if not inserida:
                    sessao.commit()
                    resultado["ja_pendentes"].append(ticker)
                    continue
                pergunta_id = inserida["id"]
            # Commit ANTES de enviar: a linha PENDENTE é a trava que impede
            # outra rodada concorrente de mandar a mesma pergunta.
            sessao.commit()
        except Exception as exc:
            sessao.rollback()
            logger.warning(
                "Não foi possível registrar pergunta de %s (%s).",
                ticker, type(exc).__name__,
            )
            resultado["falhas_envio"].append(ticker)
            continue
        finally:
            sessao.close()

        try:
            message_id = enviar(candidato, pergunta_id)
        except Exception:
            logger.warning("Envio da pergunta de %s falhou.", ticker,
                           exc_info=True)
            message_id = None
        sessao = session_factory()
        try:
            if message_id:
                sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET chat_id = :chat_id, message_id = :message_id,
                           tentativas_envio = tentativas_envio + 1,
                           enviado_em = CURRENT_TIMESTAMP,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE id = :id AND status = 'PENDENTE'
                """), {"id": pergunta_id,
                       "chat_id": str(_chat_administrador() or "") or None,
                       "message_id": int(message_id)})
                resultado["enviadas"].append(ticker)
            else:
                sessao.execute(text("""
                    UPDATE perguntas_classificacao_fii
                       SET status = 'FALHA_ENVIO',
                           tentativas_envio = tentativas_envio + 1,
                           atualizado_em = CURRENT_TIMESTAMP
                     WHERE id = :id AND status = 'PENDENTE'
                """), {"id": pergunta_id})
                resultado["falhas_envio"].append(ticker)
            sessao.commit()
        except Exception:
            sessao.rollback()
            logger.warning(
                "Pergunta de %s enviada sem registrar message_id.", ticker,
                exc_info=True,
            )
            if message_id:
                resultado["enviadas"].append(ticker)
        finally:
            sessao.close()
    return resultado


def _abrir_planilha(planilha=None):
    if planilha is not None:
        return planilha
    import config
    from modules.utils import conectar_gspread

    return conectar_gspread().open_by_url(config.SPREADSHEET_URL)


def _linha_planilha(aba, ticker):
    for indice, linha in enumerate(aba.get_all_values()[1:], start=2):
        if str(linha[0] if linha else "").strip().upper() == ticker:
            return indice, linha
    return None, None


def _atualizar_planilha_classificacao(planilha, ticker, tipo, segmento):
    """Atualiza B/C; cria a linha mínima se o FII ainda não estiver nela."""
    aba = _abrir_planilha(planilha).worksheet("BD_FIIs")
    indice, _linha = _linha_planilha(aba, ticker)
    criada = indice is None
    if criada:
        indice = len(aba.get_all_values()) + 1
    atualizacoes = [
        {"range": f"B{indice}", "values": [[tipo]]},
        {"range": f"C{indice}", "values": [[segmento]]},
    ]
    if criada:
        # Mesma linha mínima do scraper para FII novato: ticker +
        # classificação + pendências de IA; indicadores chegam na coleta.
        atualizacoes.extend([
            {"range": f"A{indice}", "values": [[ticker]]},
            {"range": f"K{indice}", "values": [["Pendente de IA"]]},
            {"range": f"L{indice}", "values": [["Pendente de IA"]]},
        ])
    aba.batch_update(atualizacoes, value_input_option="USER_ENTERED")
    return {"linha": indice, "criada": criada}


def _classificacao_ja_resolvida(sessao, ativo_id, ticker, planilha=None):
    """(tipo, segmento, via) se outra via já classificou; senão None."""
    from sqlalchemy import text

    manual = sessao.execute(text("""
        SELECT classe, segmento FROM sobreposicoes_manuais_ativos
         WHERE ativo_id = :ativo_id AND bloqueado IS TRUE
    """), {"ativo_id": ativo_id}).mappings().first()
    if manual:
        return (manual["classe"], manual["segmento"], "bloqueio manual")
    evidencia = sessao.execute(text("""
        SELECT classe, segmento, fonte FROM evidencias_taxonomia_ativos
         WHERE ativo_id = :ativo_id AND aplicado IS TRUE
         ORDER BY criado_em DESC, id DESC LIMIT 1
    """), {"ativo_id": ativo_id}).mappings().first()
    if (evidencia and evidencia["classe"] in MACROS_FII
            and not _desconhecido(evidencia["segmento"])):
        return (evidencia["classe"], evidencia["segmento"],
                f"evidência {evidencia['fonte']}")
    aba = _abrir_planilha(planilha).worksheet("BD_FIIs")
    _indice, linha = _linha_planilha(aba, ticker)
    if linha:
        tipo = str(linha[1] if len(linha) > 1 else "").strip()
        segmento = str(linha[2] if len(linha) > 2 else "").strip()
        if tipo in MACROS_FII and not _desconhecido(segmento):
            return tipo, segmento, "BD_FIIs"
    return None


def responder_pergunta_classificacao(pergunta_id, codigo, planilha=None,
                                     session_factory=None):
    """Aplica a escolha do administrador uma única vez.

    Retorna dict com ``status`` em respondida/ja_encerrada/encerrada_outra_via/
    nao_encontrada. Levanta exceção em falha de banco/planilha, com a
    pergunta continuando PENDENTE para nova tentativa pelo mesmo botão.
    """
    from sqlalchemy import text

    if codigo not in OPCOES_CLASSIFICACAO:
        raise ValueError("opcao_classificacao_invalida")
    session_factory = session_factory or _session_factory_padrao()
    sessao = session_factory()
    try:
        pergunta = sessao.execute(text("""
            SELECT id, ativo_id, ticker, status, contexto
              FROM perguntas_classificacao_fii WHERE id = :id
        """), {"id": int(pergunta_id)}).mappings().first()
        if not pergunta:
            return {"status": "nao_encontrada"}
        ticker = str(pergunta["ticker"]).strip().upper()
        if pergunta["status"] != "PENDENTE":
            return {"status": "ja_encerrada", "ticker": ticker,
                    "pergunta_status": pergunta["status"]}
        ativo = sessao.execute(text("""
            SELECT id FROM ativos
             WHERE upper(ticker) = :ticker AND tipo = 'FII'
        """), {"ticker": ticker}).mappings().first()
        if not ativo:
            raise RuntimeError("ativo_fii_nao_encontrado")
        ativo_id = ativo["id"]
        resolvida = _classificacao_ja_resolvida(
            sessao, ativo_id, ticker, planilha)
        if resolvida:
            sessao.execute(text("""
                UPDATE perguntas_classificacao_fii
                   SET status = 'ENCERRADA', encerrado_em = CURRENT_TIMESTAMP,
                       atualizado_em = CURRENT_TIMESTAMP
                 WHERE id = :id AND status = 'PENDENTE'
            """), {"id": pergunta["id"]})
            sessao.commit()
            tipo, segmento, via = resolvida
            return {"status": "encerrada_outra_via", "ticker": ticker,
                    "tipo": tipo, "segmento": segmento, "via": via}
        contexto = pergunta["contexto"] or {}
        if isinstance(contexto, str):
            try:
                contexto = json.loads(contexto)
            except ValueError:
                contexto = {}
        tipo, segmento = segmento_para_resposta(codigo, contexto)
        # Reivindica a resposta antes das demais escritas: clique duplo ou
        # concorrente não grava evidência duas vezes. Tudo na mesma
        # transação; se a planilha falhar, o rollback mantém PENDENTE.
        reivindicada = sessao.execute(text("""
            UPDATE perguntas_classificacao_fii
               SET status = 'RESPONDIDA', resposta_tipo = :tipo,
                   resposta_segmento = :segmento,
                   respondido_em = CURRENT_TIMESTAMP,
                   atualizado_em = CURRENT_TIMESTAMP
             WHERE id = :id AND status = 'PENDENTE'
        """), {"id": pergunta["id"], "tipo": tipo, "segmento": segmento})
        if not reivindicada.rowcount:
            sessao.rollback()
            return {"status": "ja_encerrada", "ticker": ticker}
        sessao.execute(text("""
            INSERT INTO sobreposicoes_manuais_ativos
                (ativo_id, classe, segmento, estrategia, bloqueado, origem,
                 atualizado_em)
            VALUES (:ativo_id, :classe, :segmento, NULL, TRUE,
                    'TELEGRAM_ADMIN', CURRENT_TIMESTAMP)
            ON CONFLICT (ativo_id) DO UPDATE SET
                classe = EXCLUDED.classe, segmento = EXCLUDED.segmento,
                estrategia = EXCLUDED.estrategia, bloqueado = TRUE,
                origem = 'TELEGRAM_ADMIN',
                atualizado_em = CURRENT_TIMESTAMP
        """), {"ativo_id": ativo_id, "classe": tipo, "segmento": segmento})
        sessao.execute(text("""
            INSERT INTO evidencias_taxonomia_ativos
                (ativo_id, classe, segmento, fonte, documento_id, trecho,
                 confianca, aplicado)
            VALUES (:ativo_id, :classe, :segmento, 'DECISAO_MANUAL_TELEGRAM',
                    NULL, :trecho, 'ALTA', TRUE)
        """), {
            "ativo_id": ativo_id, "classe": tipo, "segmento": segmento,
            "trecho": (
                f"Administrador escolheu {tipo} / {segmento} no Telegram "
                f"(pergunta {pergunta['id']})."
            ),
        })
        try:
            # Savepoint: catálogo é espelho; se ele falhar, a decisão
            # (bloqueio + evidência + planilha) continua válida.
            with sessao.begin_nested():
                sessao.execute(text("""
                    UPDATE ativos_catalogo
                       SET setor = :segmento,
                           data_atualizacao = CURRENT_TIMESTAMP
                     WHERE upper(ticker) = :ticker AND tipo = 'FII'
                """), {"ticker": ticker, "segmento": segmento})
        except Exception:
            logger.warning("Catálogo não sincronizado para %s.", ticker,
                           exc_info=True)
        planilha_resultado = _atualizar_planilha_classificacao(
            planilha, ticker, tipo, segmento)
        sessao.commit()
        return {
            "status": "respondida", "ticker": ticker, "tipo": tipo,
            "segmento": segmento, "planilha": planilha_resultado,
        }
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()


def processar_callback_pergunta(call, bot, obter_papel, papel_admin,
                               responder=None):
    """Handler testável do botão; só o administrador decide."""
    dados = str(getattr(call, "data", "") or "")
    partes = dados.split("_")
    # classfii_<id>_<codigo>
    if len(partes) != 3 or partes[0] != "classfii":
        bot.answer_callback_query(call.id, "Botão inválido.")
        return {"status": "invalido"}
    autor_id = getattr(getattr(call, "from_user", None), "id", None)
    if obter_papel(autor_id) != papel_admin:
        bot.answer_callback_query(
            call.id, "Somente o administrador pode classificar este FII.")
        return {"status": "negado"}
    responder = responder or responder_pergunta_classificacao
    try:
        resultado = responder(int(partes[1]), partes[2])
    except Exception:
        logger.warning("Falha ao responder pergunta de classificação.",
                       exc_info=True)
        bot.answer_callback_query(
            call.id, "⚠️ Não consegui gravar. Tente novamente.")
        return {"status": "erro"}
    chat_id = call.message.chat.id
    message_id = call.message.message_id
    if resultado.get("status") == "respondida":
        texto = (
            f"✅ {resultado['ticker']} classificado como "
            f"{resultado['tipo']} / {resultado['segmento']}.\n"
            "Decisão manual bloqueada e BD_FIIs atualizada."
        )
    elif resultado.get("status") == "encerrada_outra_via":
        texto = (
            f"ℹ️ {resultado.get('ticker', 'Este FII')} já foi classificado "
            f"por outra via ({resultado.get('tipo') or 'N/D'} / "
            f"{resultado.get('segmento') or 'N/D'}). Pergunta encerrada "
            "sem alterar a classificação."
        )
    else:
        texto = "ℹ️ Esta pergunta já foi encerrada."
    bot.answer_callback_query(call.id, "Registrado.")
    try:
        bot.edit_message_text(
            texto, chat_id, message_id, reply_markup=None)
    except Exception:
        logger.debug("Não foi possível editar a pergunta respondida.",
                     exc_info=True)
        try:
            bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id, reply_markup=None)
        except Exception:
            logger.debug("Não foi possível remover os botões.",
                         exc_info=True)
    return resultado

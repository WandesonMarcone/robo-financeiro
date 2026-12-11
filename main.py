import hashlib
import hmac
import logging
import os
import sys
import time

import telebot
from flask import Flask, request

# 1. Configurações Globais
import config

# 2. O Loader (Coração do bot - NÃO instanciar o bot novamente!)
from bot.loader import bot, bot as tele_bot

# 3. Registrando os Comandos e Menus (Essencial para o bot "ouvir" o Telegram)
# Ordem importante: bot.cadastro, bot.central_controles, bot.favoritos e
# bot.menu_principal sao registrados ANTES de bot.callbacks_menus. O telebot
# executa apenas o primeiro handler de callback cujo filtro casa, e
# bot.callbacks_menus registra um handler generico (func=lambda call: True).
# Registrar os modulos de fluxo especifico primeiro garante que seus callbacks
# (cad_*, adm_*, favoritos_*, favadd_*, favnew_*, favrem_*, troca_*, trocaadm_*,
# minha_*, etc.) sejam
# tratados por eles, e nao engolidos pelo handler generico (que responderia
# "botao invalido" a Central de Controles).
import bot.cadastro
import bot.central_controles
import bot.favoritos
import bot.trocas
import bot.menu_principal
import bot.comandos
import bot.handlers
import bot.callbacks_revisao
import bot.callbacks_menus

# 5. Banco de Dados (conexão centralizada e normalizada)
from pipeline_dados.banco_dados import Base
from pipeline_dados.conexao import obter_engine
from pipeline_dados.modelos_catalogo import BaseCatalogo
from services.tarefas_longas import retomar_tarefas_interrompidas

logger = logging.getLogger("robo.main")

URL_WEBHOOK_PADRAO = "https://robo-fii-v2.onrender.com"

# ==========================================
# 🌐 SERVIDOR WEB E WEBHOOK (RENDER)
# ==========================================
app = Flask(__name__)
from services.admin_api import admin_api
from services.portfolio_api import portfolio_api
from services.logo_api import logo_api
app.register_blueprint(admin_api)
app.register_blueprint(portfolio_api)
app.register_blueprint(logo_api)


def _caminho_webhook():
    """Usa um identificador opaco para não expor o token nos logs HTTP."""
    segredo = (
        os.environ.get("TELEGRAM_WEBHOOK_SECRET")
        or config.TELEGRAM_BOT_TOKEN
        or ""
    )
    digest = hashlib.sha256(segredo.encode("utf-8")).hexdigest()
    return f"/telegram/{digest}"


CAMINHO_WEBHOOK = _caminho_webhook()


@app.route(CAMINHO_WEBHOOK, methods=['POST'])
def webhook_handler():
    segredo_webhook = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if segredo_webhook:
        cabecalho_segredo = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not hmac.compare_digest(cabecalho_segredo, segredo_webhook):
            logger.warning("TELEGRAM - webhook rejeitado (secret token invalido).")
            return "Erro", 403

    content_type = (request.content_type or "").split(";")[0].strip().lower()
    if request.is_json or content_type == "application/json":
        json_string = request.get_data(as_text=True)
        try:
            update = telebot.types.Update.de_json(json_string)
        except Exception:
            logger.exception("TELEGRAM - payload JSON invalido recebido no webhook.")
            return "OK", 200

        if update is None:
            logger.warning("TELEGRAM - update vazio ou invalido ignorado no webhook.")
            return "OK", 200

        chat_id = None
        if getattr(update, "message", None):
            chat_id = update.message.chat.id
        elif getattr(update, "edited_message", None):
            chat_id = update.edited_message.chat.id
        elif getattr(update, "callback_query", None) and update.callback_query.message:
            chat_id = update.callback_query.message.chat.id
        if chat_id is not None:
            logger.info("TELEGRAM DIAGNOSTICO - chat_id recebido: %s", chat_id)

        try:
            # CORREÇÃO: Usamos tele_bot para processar as mensagens, e não a pasta 'bot'
            tele_bot.process_new_updates([update])
        except Exception:
            logger.exception("TELEGRAM - erro nao tratado ao processar update no webhook.")

        return "OK", 200
    return "Erro", 403


@app.route('/')
def index():
    return "Bot Institucional Ativo e Operante!", 200


# Sem agendador interno (itens 41/42, 11/12/2026): o plano Free do
# Render dorme apos 15 min sem trafego, entao alarmes dentro do servico
# nao tocavam (caso real: retry das 07:30 nunca rodou). Todo trabalho
# agendado roda fora daqui, via cron-job.org disparando workflows do
# GitHub Actions; este servico atende apenas HTTP (webhook do bot,
# Central de Controle, logos e API da carteira). Manter o servico
# acordado com ping de keep-alive NAO pode ressuscitar alarmes
# duplicados -- por isso nao ha agendador interno aqui.


def _flag_ativa(nome):
    return str(os.environ.get(nome, "")).strip().lower() in {"1", "true", "yes", "on"}


def criar_tabelas_se_solicitado():
    """Cria as tabelas dos modelos SOMENTE se explicitamente solicitado.

    Decisão (correção de inicialização): a aplicação NÃO executa
    ``Base.metadata.create_all`` automaticamente. O banco Neon já possui as
    tabelas (inclusive tabelas que não são representadas pelos modelos) e a
    criação de schema no boot poderia alterar um banco de produção. A criação
    permanece disponível de forma opt-in (``CRIAR_TABELAS=1``) para ambientes de
    desenvolvimento limpos.
    """
    if not _flag_ativa("CRIAR_TABELAS"):
        logger.info(
            "Criacao automatica de tabelas desativada "
            "(defina CRIAR_TABELAS=1 para habilitar em desenvolvimento)."
        )
        return
    engine = obter_engine()
    Base.metadata.create_all(engine)
    BaseCatalogo.metadata.create_all(engine)
    logger.info("Tabelas verificadas/criadas a pedido (CRIAR_TABELAS=1).")


def configurar_webhook():
    """Registra o webhook do Telegram. O token nunca é exposto em log."""
    base = (os.environ.get("WEBHOOK_BASE_URL") or URL_WEBHOOK_PADRAO).rstrip("/")
    nova_url = f"{base}{CAMINHO_WEBHOOK}"
    segredo = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip() or None
    try:
        info = tele_bot.get_webhook_info()
        if getattr(info, "url", None) == nova_url:
            logger.info("Webhook ja configurado no domínio %s; mantendo registro atual.", base)
            return
    except Exception as exc:
        logger.warning("TELEGRAM - nao foi possivel consultar webhook atual (%s).", type(exc).__name__)

    try:
        tele_bot.remove_webhook()
        time.sleep(1)
        kwargs_webhook = {"url": nova_url}
        if segredo:
            kwargs_webhook["secret_token"] = segredo
        tele_bot.set_webhook(**kwargs_webhook)
        logger.info("Webhook configurado em caminho opaco no domínio %s", base)
    except Exception as exc:
        logger.exception("TELEGRAM - falha ao configurar webhook (%s).", type(exc).__name__)


def _em_teste():
    """Importacao em unittest/pytest nao deve agendar jobs nem registrar webhook."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return any(
        nome in sys.modules
        for nome in ("unittest", "pytest", "_pytest")
    )


def _eh_wsgi_producao():
    """Gunicorn (e equivalentes) importam o modulo sem ``__main__``.

    Sem isso o agendador so subia com ``ROBO_INICIAR_NO_IMPORT=1`` ou
    ``python main.py``, e o cron das 08:00 nunca disparava no Render.
    """
    if _em_teste():
        return False
    if __name__ == "__main__":
        return False
    if "gunicorn" in sys.modules:
        return True
    servidor = (os.environ.get("SERVER_SOFTWARE") or "").lower()
    if "gunicorn" in servidor:
        return True
    if os.environ.get("RENDER"):
        return True
    return any(
        chave.startswith("GUNICORN_") or chave.startswith("RENDER_")
        for chave in os.environ
    )


def inicializar_aplicacao():
    """Efeitos colaterais de produção (chamados explicitamente no boot)."""
    criar_tabelas_se_solicitado()
    configurar_webhook()
    retomar_tarefas_interrompidas()


def main():
    inicializar_aplicacao()
    porta = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=porta)


# Importacao em testes permanece limpa. Em Gunicorn/Render o boot completo
# roda sem exigir ROBO_INICIAR_NO_IMPORT. A flag continua como opt-in extra.
if _flag_ativa("ROBO_INICIAR_NO_IMPORT") or _eh_wsgi_producao():
    inicializar_aplicacao()


if __name__ == "__main__":
    main()

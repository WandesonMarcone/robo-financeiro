import logging
import os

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
import bot.callbacks_classificacao_fii
import bot.callbacks_menus

# 5. Banco de Dados (conexão centralizada e normalizada)
from pipeline_dados.banco_dados import Base
from pipeline_dados.conexao import obter_engine
from pipeline_dados.modelos_catalogo import BaseCatalogo
from services.fila_updates_telegram import ACEITO, CHEIA, FilaUpdatesTelegram
from services.tarefas_longas import retomar_tarefas_interrompidas
from services.webhook_telegram import (
    caminho_webhook,
    registrar_webhook,
    segredo_webhook_valido,
)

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


# Caminho opaco e estável, derivado só do token do bot: configurar, trocar ou
# remover TELEGRAM_WEBHOOK_SECRET nunca muda a URL registrada (item 13).
CAMINHO_WEBHOOK = caminho_webhook(config.TELEGRAM_BOT_TOKEN)

# Webhook rápido + processamento serial em background, com deduplicação por
# update_id contra retry do Telegram (auditoria 15/12/2026, item f). Ver
# services/fila_updates_telegram.py para o limite (memória do processo) e o
# desenho da caixa de entrada durável.
_fila_updates = FilaUpdatesTelegram(
    lambda update: tele_bot.process_new_updates([update])
)


@app.route(CAMINHO_WEBHOOK, methods=['POST'])
def webhook_handler():
    segredo_webhook = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    cabecalho_segredo = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
    if not segredo_webhook_valido(cabecalho_segredo, segredo_webhook):
        logger.warning("TELEGRAM - webhook rejeitado (secret token invalido).")
        return "Erro", 403

    content_type = (request.content_type or "").split(";")[0].strip().lower()
    if request.is_json or content_type == "application/json":
        json_string = request.get_data(as_text=True)
        try:
            update = telebot.types.Update.de_json(json_string)
        except Exception:
            # Payload ilegível não vira ação: status correto é 400, não um
            # 200 que finge sucesso (item f). Retry não conserta JSON quebrado.
            logger.warning(
                "TELEGRAM - payload JSON invalido recebido no webhook."
            )
            return "Erro", 400

        if update is None:
            logger.warning("TELEGRAM - update vazio ou invalido ignorado no webhook.")
            return "OK", 200

        # Sem log de chat_id (item c) e sem processar aqui dentro: enfileira
        # e responde já. Duplicado (retry) também é 200, sem reexecutar.
        resultado = _fila_updates.enfileirar(
            getattr(update, "update_id", None), update
        )
        if resultado == CHEIA:
            # 503 faz o Telegram tentar de novo; o id não foi marcado, então
            # a nova tentativa pode ser aceita. Nada é perdido em silêncio.
            logger.warning("TELEGRAM - fila de updates cheia; pedindo retry.")
            return "Erro", 503
        if resultado != ACEITO:
            logger.info("TELEGRAM - update duplicado ignorado (retry).")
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
    """Registra o webhook do Telegram. O token nunca é exposto em log.

    ``setWebhook`` direto e idempotente em toda inicialização, sem
    ``remove_webhook()`` prévio: definir, trocar ou remover
    ``TELEGRAM_WEBHOOK_SECRET`` e reiniciar reflete no ``secret_token``
    registrado mesmo com a URL igual (item 13).
    """
    base = (os.environ.get("WEBHOOK_BASE_URL") or URL_WEBHOOK_PADRAO).rstrip("/")
    segredo = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip() or None
    try:
        registrar_webhook(tele_bot, base, CAMINHO_WEBHOOK, segredo)
    except Exception as exc:
        logger.exception("TELEGRAM - falha ao configurar webhook (%s).", type(exc).__name__)


from services.inicializacao_app import eh_wsgi_producao


def _eh_wsgi_producao():
    # A detecção vive em services.inicializacao_app: a presença de
    # ``unittest`` em sys.modules NÃO indica teste (ele é importado
    # transitivamente via googleapiclient/httplib2/pyparsing), e tratá-la
    # como teste impedia o boot de produção — o setWebhook com
    # secret_token nunca era chamado no Render (item 13).
    return eh_wsgi_producao(__name__)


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

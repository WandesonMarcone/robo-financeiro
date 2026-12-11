"""Webhook do Telegram: caminho estável e segredo do header (item 13).

Três problemas que este módulo resolve:

1. O caminho do webhook era derivado do próprio ``TELEGRAM_WEBHOOK_SECRET``
   (quando definido). Definir o segredo mudava o caminho e a rota antiga
   deixava de existir. Agora o caminho é derivado só do token do bot — que é
   exatamente como o registro vigente foi feito (o segredo nunca esteve
   definido no Render), então a URL atual não muda quando o segredo for
   configurado.
2. O registro chamava ``remove_webhook()``, aguardava ~1s e só então
   registrava a nova URL: janela sem webhook e risco se algo falhasse no
   meio. Agora é um único ``setWebhook`` direto, que substitui o registro
   anterior sem janela.
3. Se a URL registrada já fosse igual à esperada, o registro retornava sem
   atualizar o ``secret_token`` — impossível definir/rotacionar o segredo só
   reiniciando o serviço (``getWebhookInfo`` não expõe o segredo registrado).
   Agora ``setWebhook`` é chamado em toda inicialização, de forma
   idempotente: definir, trocar ou remover ``TELEGRAM_WEBHOOK_SECRET`` e
   reiniciar reflete no registro mesmo com a URL igual.

Sem a variável definida, o comportamento vigente é preservado: nenhum
``secret_token`` é registrado e o header não é exigido.
"""
import hashlib
import hmac
import logging

logger = logging.getLogger("robo.webhook_telegram")


def caminho_webhook(token_bot):
    """Caminho opaco e estável, derivado só do token do bot.

    Independente de ``TELEGRAM_WEBHOOK_SECRET``: configurar, trocar ou
    remover o segredo do header nunca muda a URL registrada.
    """
    digest = hashlib.sha256((token_bot or "").encode("utf-8")).hexdigest()
    return f"/telegram/{digest}"


def segredo_webhook_valido(cabecalho, segredo):
    """Confere o header ``X-Telegram-Bot-Api-Secret-Token``.

    Sem segredo configurado, aceita (comportamento vigente, antes da
    configuração no Render). Com segredo, exige igualdade em tempo constante;
    header ausente ou incorreto é rejeitado.
    """
    if not segredo:
        return True
    return hmac.compare_digest(cabecalho or "", segredo)


def registrar_webhook(bot, base_url, caminho, segredo):
    """Registra/atualiza o webhook com um único ``setWebhook`` idempotente.

    Nunca chama ``remove_webhook()`` antes (sem janela sem webhook) e nunca
    pula a chamada por a URL já ser a mesma (é assim que definir/rotacionar o
    segredo reflete no registro). ``segredo`` vazio/None registra sem
    ``secret_token``. Retorna a URL registrada; nunca loga token nem segredo.
    """
    base = (base_url or "").rstrip("/")
    url = f"{base}{caminho}"
    bot.set_webhook(url=url, secret_token=segredo or None)
    logger.info(
        "Webhook registrado em caminho opaco no domínio %s (secret_token %s).",
        base,
        "configurado" if segredo else "ausente",
    )
    return url

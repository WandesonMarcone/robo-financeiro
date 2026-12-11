"""Botões da pergunta de classificação de FII sem evidência.

O envio da pergunta acontece na rotina diária (GitHub Actions), mas a
resposta chega pelo webhook do Render: este módulo registra o handler do
callback ``classfii_<id>_<codigo>``. A autorização é revalidada aqui pelo
papel do autor (``bot.permissoes`` já classifica o prefixo como admin antes
do despacho — defesa em profundidade, como nos callbacks de revisão).
"""
import logging

from bot import permissoes
from bot.loader import bot
from services.pergunta_classificacao_fii import (
    PREFIXO_CALLBACK,
    processar_callback_pergunta,
)

logger = logging.getLogger("robo.classificacao_fii")


@bot.callback_query_handler(
    func=lambda call: str(call.data or "").startswith(PREFIXO_CALLBACK))
def responder_classificacao_fii(call):
    return processar_callback_pergunta(
        call, bot, permissoes.obter_papel, permissoes.PAPEL_ADMIN)

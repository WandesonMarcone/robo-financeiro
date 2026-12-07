"""Análise de relatório gerencial de FII pela IA real (dupla checagem).

Antes esta função devolvia um resumo fixo (hardcoded) e descartava o
prompt — a extração nunca chegava a acontecer. Agora ela delega para
``services.extracao_gerencial_fiis`` (dupla checagem via
``modules/module_ia.py``) e monta o alerta do Telegram com os dados
reais extraídos. Em divergência entre as duas IAs, ou sem dado no
relatório, o alerta diz isso explicitamente em vez de inventar número.
"""
import config
from bot.loader import bot
from bot.telegram_utils import escapar_markdown
from modules.leitor_pdf import extrair_texto_com_paginas  # Importa a ferramenta de PDF
from services.extracao_gerencial_fiis import (
    STATUS_CONCORDANTE,
    extrair_dados_gerencial_dupla,
    formatar_para_planilha,
)


def _linha(rotulo, valor):
    if valor is None:
        return f"{rotulo}: não informado no relatório"
    return f"{rotulo}: {valor}"


def processar_relatorio_com_ia(url_pdf, ticker):
    """
    1. Extrai o texto do PDF usando a ferramenta com páginas marcadas.
    2. Extrai WALT, alavancagem, inquilinos e vacância pela IA real,
       com dupla checagem (nada é inventado: sem prova, é null).
    3. Envia o alerta formatado para o Telegram.
    Retorna a extração (dict) quando concordante, senão None.
    """
    print(f"📄 [IA] Baixando e lendo o PDF de {ticker}...")
    texto_pdf = extrair_texto_com_paginas(url_pdf)

    if not texto_pdf:
        print(f"❌ [IA] Falha ao extrair texto do PDF para {ticker}")
        return None

    try:
        print("🧠 [IA] Enviando dados para a Inteligência Artificial...")
        extracao, metadados = extrair_dados_gerencial_dupla(texto_pdf, ticker)
    except Exception as erro:
        print(f"❌ [Erro na IA] Falha ao processar a IA para {ticker}: {erro}")
        return None

    ticker_esc = escapar_markdown(ticker)
    url_segura = str(url_pdf or "").replace(")", "%29")
    if metadados.get("status") != STATUS_CONCORDANTE:
        divergencias = "; ".join(metadados.get("divergencias") or []) or "sem detalhes"
        mensagem = f"""
🚨 *Relatório Gerencial Analisado: {ticker_esc}*

⚠️ *Extração divergente — aguardando revisão:*
{escapar_markdown(divergencias)}

Nenhum dado foi gravado na planilha ou no Neon.
🔗 [Abrir PDF Original Completo]({url_segura})
        """.strip()
        try:
            bot.send_message(config.TELEGRAM_CHAT_ID, mensagem, parse_mode="Markdown")
        except Exception:
            bot.send_message(config.TELEGRAM_CHAT_ID, mensagem)
        print(f"⚠️ [IA] Extração divergente para {ticker}; nada gravado.")
        return None

    valores = formatar_para_planilha(extracao)
    inquilinos = extracao.get("inquilinos") or []
    linhas_inquilinos = (
        "\n".join(
            f"• {escapar_markdown(item['nome'])}: "
            f"{item['pct_receita'] if item.get('pct_receita') is not None else 'sem %'}"
            f"{'%' if item.get('pct_receita') is not None else ''}"
            for item in inquilinos
        )
        if inquilinos
        else "Não informado no relatório"
    )
    mensagem = f"""
🚨 *Relatório Gerencial Analisado: {ticker_esc}*

📝 *Dados extraídos do relatório:*
{_linha("Prazo médio (WALT)", valores["K"])}
{_linha("Alavancagem", valores["L"])}
{_linha("Vacância física", valores["H"])}

🏢 *Inquilinos/Portfólio:*
{linhas_inquilinos}

🔗 [Abrir PDF Original Completo]({url_segura})

⚙️ _Extração por dupla checagem de IA; campos sem prova no relatório ficam como não informados._
    """.strip()

    try:
        bot.send_message(config.TELEGRAM_CHAT_ID, mensagem, parse_mode="Markdown")
    except Exception as erro_md:
        texto_erro = str(erro_md).lower()
        if "can't parse entities" in texto_erro or "can't find end of the entity" in texto_erro:
            bot.send_message(config.TELEGRAM_CHAT_ID, mensagem)
        else:
            raise
    print(f"✅ [IA] Análise de {ticker} enviada com sucesso para o Telegram!")
    return extracao

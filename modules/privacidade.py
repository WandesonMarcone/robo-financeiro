"""Mascaramento e redação básica de dados pessoais (auditoria 15/12/2026).

Usado para não duplicar dados pessoais em logs do Render, no cartão de
aprovação enviado ao admin no Telegram e nos trechos de relatório enviados
à IA interativa.

Limite honesto: isto é uma redação por padrões (e-mail, CPF e telefone
formatados), **não** anonimização total. Nomes de pessoas/empresas,
endereços escritos por extenso e outros identificadores em texto livre
continuam podendo aparecer; relatórios de FII/ação são documentos públicos
da B3/CVM, e é esse o contexto em que a redação é aplicada.
"""

import re

_RX_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_RX_CPF_FORMATADO = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
# 11 dígitos seguidos: CPF sem formatação ou celular com DDD. Em trecho de
# relatório financeiro, uma sequência assim não é um indicador útil.
_RX_ONZE_DIGITOS = re.compile(r"\b\d{11}\b")
_RX_TELEFONE = re.compile(
    r"(?:\+55[\s-]?)?(?:\(\d{2}\)\s?|\b\d{2}\s)9?\d{4}[- ]\d{4}\b"
)


def mascarar_identificador(valor):
    """``***1234`` para IDs longos; ``***`` para curtos; ``-`` se vazio."""
    if valor is None or str(valor) == "":
        return "-"
    texto = str(valor)
    return f"***{texto[-4:]}" if len(texto) > 4 else "***"


def mascarar_id_longo(valor):
    """Mascara só IDs longos (ex.: Telegram); ids internos curtos ficam.

    A trilha de auditoria mistura id interno da solicitação (sequencial,
    necessário para rastrear) com Telegram User ID (dado pessoal). IDs com
    mais de 6 dígitos são tratados como pessoais e mascarados.
    """
    if valor is None or str(valor) == "":
        return "-"
    texto = str(valor)
    if len(texto.lstrip("-")) > 6:
        return mascarar_identificador(texto)
    return texto


def mascarar_email(email):
    """``j***@exemplo.com``: reconhece o domínio sem expor a caixa."""
    texto = str(email or "").strip()
    if not texto or "@" not in texto:
        return "Não informado" if not texto else "***"
    local, _, dominio = texto.partition("@")
    inicial = local[:1] or "*"
    return f"{inicial}***@{dominio}" if dominio else f"{inicial}***"


def mascarar_username(username):
    """``@jo***`` sem expor o username completo."""
    texto = str(username or "").strip().lstrip("@")
    if not texto:
        return None
    return f"@{texto[:2]}***" if len(texto) > 2 else "@***"


def redigir_dados_pessoais(texto):
    """Remove e-mails, CPFs e telefones formatados de um texto livre.

    Não promete anonimização total (ver docstring do módulo): nomes e
    outros dados em texto livre não são detectados por padrão.
    """
    bruto = str(texto or "")
    if not bruto:
        return bruto
    bruto = _RX_EMAIL.sub("[e-mail removido]", bruto)
    bruto = _RX_CPF_FORMATADO.sub("[CPF removido]", bruto)
    bruto = _RX_TELEFONE.sub("[telefone removido]", bruto)
    bruto = _RX_ONZE_DIGITOS.sub("[número removido]", bruto)
    return bruto

"""Classificação de FII derivada da composição declarada à CVM.

Fonte gratuita e oficial: informe mensal estruturado de FII (dados abertos
da CVM, o mesmo ZIP que ``pipeline_dados/coletor_fiis.py`` já coleta).
O CSV não traz a classificação ANBIMA (``Mandato`` vem vazio desde a
adaptação à Resolução CVM 175) e o ``Segmento_Atuacao`` é ambíguo
("Multicategoria"/"Logística" servem para papel e tijolo). O que o informe
traz de confiável é a composição da carteira (``ativo_passivo``): quanto
está em imóveis/direitos reais, em CRI/LCI/títulos e em cotas de FIIs.

A derivação é conservadora de propósito: só classifica quando a carteira
declarada é inequivocamente de papel ou de tijolo. Fundo que investe via
cotas de outros FIIs (GARE11, CPTS11) ou com carteira mista fica sem
classificação por esta via (``None``) — quem resolve esses casos é o
catálogo verificado/documento oficial, nunca um chute.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date

URL_INFORME_MENSAL = (
    "https://dados.cvm.gov.br/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{ano}.zip"
)

# Limiar = regra dos 2/3 da ANBIMA, validado em 11/12/2026 contra o
# informe de out/2026: papel >= 2/3 acerta KNSC11/KNCR11/VGIR11/MCCI11/
# MXRF11/CVBI11 (com o CNPJ correto de cada fundo) e imóveis+SPE >= 2/3
# acerta HGLG11/XPLG11/GGRC11 (68,6% somando SPE)/TRXF11 (73,6%).
# GARE11 (73% em cotas de FIIs) fica de fora de propósito: sem
# look-through, composição não prova mandato.
_LIMIAR_DOMINANTE = 2 / 3
_LIMIAR_RESIDUAL = 0.20

_CAMPOS_PAPEL = (
    "CRI_CRA", "CRI", "LCI_LCA", "LCI", "Letras_Hipotecarias", "LIG",
    "Debentures", "Cedulas_Debentures", "Notas_Promissorias",
)
_CAMPOS_SPE = (
    "Acoes_Sociedades_Atividades_FII", "Cotas_Sociedades_Atividades_FII",
    "FIP", "CEPAC",
)


def _numero(valor) -> float:
    try:
        return float(str(valor or "").strip().replace(",", ".") or 0)
    except (TypeError, ValueError):
        return 0.0


def _cnpj_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def resumir_composicao(linha_ativo_passivo):
    """Percentuais da carteira declarada, ou ``None`` sem total investido.

    Usado tanto pela derivação quanto pela pergunta ao administrador: mesmo
    quando a composição não prova o mandato, os percentuais são contexto
    honesto para a decisão manual.
    """
    linha = linha_ativo_passivo or {}
    total = _numero(linha.get("Total_Investido"))
    if total <= 0:
        return None
    imoveis = _numero(linha.get("Direitos_Bens_Imoveis")) + _numero(
        linha.get("Outros_Direitos_Reais"))
    spe = sum(_numero(linha.get(campo)) for campo in _CAMPOS_SPE)
    papel = sum(_numero(linha.get(campo)) for campo in _CAMPOS_PAPEL)
    cotas_fii = _numero(linha.get("FII"))
    pct = {
        "imoveis_spe": (imoveis + spe) / total,
        "papel": papel / total,
        "cotas_fii": cotas_fii / total,
    }
    return {
        "referencia": str(linha.get("Data_Referencia") or ""),
        "percentuais": {chave: round(valor, 4) for chave, valor in pct.items()},
    }


def derivar_classificacao_composicao(linha_ativo_passivo, segmento_atuacao=""):
    """(tipo, segmento, evidência) ou ``None`` sem evidência suficiente.

    ``linha_ativo_passivo`` é uma linha do CSV
    ``inf_mensal_fii_ativo_passivo`` (dict). Percentuais são sobre
    ``Total_Investido`` (não somar campos pai/filho: ``Direitos_Bens_Imoveis``
    já inclui terrenos e imóveis acabados/em construção).
    """
    evidencia = resumir_composicao(linha_ativo_passivo)
    if not evidencia:
        return None
    pct = evidencia["percentuais"]
    if pct["papel"] >= _LIMIAR_DOMINANTE and pct["imoveis_spe"] < _LIMIAR_RESIDUAL:
        return "Papel", "CRI", evidencia
    if pct["imoveis_spe"] >= _LIMIAR_DOMINANTE and pct["papel"] < _LIMIAR_RESIDUAL:
        from modules.taxonomia_fiis import segmento_fii_canonico

        segmento = segmento_fii_canonico(segmento_atuacao or "", "Tijolo")
        if segmento in ("N/D", "Multicategoria"):
            segmento = "Outros"
        return "Tijolo", segmento, evidencia
    return None


def _linhas_csv(arquivo_zip, trecho_nome):
    nome = next((n for n in arquivo_zip.namelist() if trecho_nome in n), None)
    if not nome:
        return []
    with arquivo_zip.open(nome) as bruto:
        texto = io.TextIOWrapper(bruto, encoding="latin1")
        return list(csv.DictReader(texto, delimiter=";"))


def composicoes_do_zip(conteudo_zip, cnpjs):
    """Mapa CNPJ -> (linha ativo_passivo mais recente, segmento_atuacao)."""
    desejados = {_cnpj_digitos(c) for c in cnpjs if _cnpj_digitos(c)}
    if not desejados:
        return {}
    arquivo = zipfile.ZipFile(io.BytesIO(conteudo_zip))
    segmentos = {}
    for linha in _linhas_csv(arquivo, "geral"):
        cnpj = _cnpj_digitos(linha.get("CNPJ_Fundo_Classe"))
        if cnpj in desejados:
            chave = (str(linha.get("Data_Referencia") or ""),
                     int(_numero(linha.get("Versao"))))
            if cnpj not in segmentos or chave > segmentos[cnpj][0]:
                segmentos[cnpj] = (chave, str(linha.get("Segmento_Atuacao") or ""))
    resultado = {}
    for linha in _linhas_csv(arquivo, "ativo_passivo"):
        cnpj = _cnpj_digitos(linha.get("CNPJ_Fundo_Classe"))
        if cnpj not in desejados:
            continue
        chave = (str(linha.get("Data_Referencia") or ""),
                 int(_numero(linha.get("Versao"))))
        if cnpj not in resultado or chave > resultado[cnpj][0]:
            resultado[cnpj] = (chave, linha)
    return {
        cnpj: (linha, segmentos.get(cnpj, (None, ""))[1])
        for cnpj, (_chave, linha) in resultado.items()
    }


def baixar_composicoes_cvm(cnpjs, ano=None, get=None):
    """Busca o informe mensal do ano (ou anterior, se ainda não publicado).

    Devolve ``{}`` em qualquer falha de rede/formato: classificação é
    descritivo, não pode derrubar a coleta. Quem chama trata ausência
    como "sem evidência" (N/D honesto).
    """
    desejados = {_cnpj_digitos(c) for c in cnpjs if _cnpj_digitos(c)}
    if not desejados:
        return {}
    if get is None:
        import requests

        def get(url):  # pragma: no cover - rede real
            return requests.get(url, timeout=60)

    ano = int(ano or date.today().year)
    for tentativa in (ano, ano - 1):
        try:
            resposta = get(URL_INFORME_MENSAL.format(ano=tentativa))
            if getattr(resposta, "status_code", 200) != 200:
                continue
            composicoes = composicoes_do_zip(resposta.content, desejados)
        except Exception:
            continue
        if composicoes:
            return composicoes
    return {}

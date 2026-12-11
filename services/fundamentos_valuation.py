"""Coleta manual e auditável dos insumos de valuation.

O motor é deliberadamente separado das rotinas noturnas e de oportunidades.
Para ações, usa DFP anual (cinco anos por padrão) e ITR corrente da CVM. Para
FIIs, usa informes mensais estruturados. Proventos e desdobramentos são
complementados pelo Yahoo até que a fonte oficial estruturada esteja disponível.

A ordem é invariável: fonte -> Neon -> Google Sheets. O banco é a fonte
central; o espelho é recuperável e nunca invalida uma persistência confirmada.
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256

import requests
from sqlalchemy import text

from pipeline_dados.coletor_fiis import normalizar_cnpj


URL_CVM = {
    "DFP": "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_{ano}.zip",
    "ITR": "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/ITR/DADOS/itr_cia_aberta_{ano}.zip",
    "FII_MENSAL": "https://dados.cvm.gov.br/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{ano}.zip",
}

# Contas comuns das demonstrações consolidadas. Descrições são usadas como
# contingência porque instituições financeiras e reapresentações podem adotar
# elencos analíticos diferentes.
CONTAS_EXATAS = {
    "1": "ativo_total",
    "1.01": "ativo_circulante",
    "1.01.01": "caixa_equivalentes",
    "2": "passivo_total",
    "2.01": "passivo_circulante",
    "2.01.04": "divida_curto_prazo",
    "2.02.01": "divida_longo_prazo",
    "2.03": "patrimonio_liquido",
    "3.01": "receita_liquida",
    "3.03": "lucro_bruto",
    "3.05": "ebit",
    "3.06": "resultado_financeiro",
    "3.07": "lucro_antes_impostos",
    "3.08": "impostos_sobre_lucro",
    "3.11": "lucro_liquido",
    "6.01": "fluxo_caixa_operacional",
    "6.02": "fluxo_caixa_investimentos",
    "6.03": "fluxo_caixa_financiamentos",
}

DESCRICOES = (
    (("patrimonio", "liquido", "atribuido", "controlador"), "patrimonio_liquido"),
    (("patrimonio", "liquido", "consolidado"), "patrimonio_liquido"),
    (("atribuido", "socios", "empresa", "controladora"), "lucro_liquido"),
    (("lucro", "prejuizo", "periodo"), "lucro_liquido"),
    (("resultado", "liquido", "periodo"), "lucro_liquido"),
    (("lucro", "acao", "basico"), "lpa_basico"),
    (("lucro", "acao", "diluido"), "lpa_diluido"),
    (("lucro", "acao"), "lpa_diluido"),
    (("depreciacao", "amortizacao"), "depreciacao_amortizacao"),
    (("depreciacoes", "amortizacoes"), "depreciacao_amortizacao"),
    (("depreciacao", "exaustao"), "depreciacao_amortizacao"),
    (("investimentos", "imobilizado"), "capex"),
    (("compra", "imobilizado"), "capex"),
    (("aquisicao", "intangivel"), "capex_intangivel"),
    (("captacao", "emprestimos"), "captacao_divida"),
    (("pagamento", "emprestimos"), "amortizacao_divida"),
    (("amortizacao", "emprestimos"), "amortizacao_divida"),
    (("aquisicao", "imobilizado"), "capex"),
    (("aquisicoes", "imobilizado"), "capex"),
    (("adicao", "imobilizado"), "capex"),
    (("dividendos", "pagos"), "dividendos_pagos"),
    (("juros", "capital", "proprio", "pagos"), "jcp_pago"),
)

METODOS_ACAO = {
    "GRAHAM": {"lpa", "vpa"},
    "BAZIN": {"dpa", "lpa", "payout"},
    "DIVIDENDOS_PRECO_TETO": {"dpa", "lpa", "payout"},
    "GORDON_DDM": {"dpa", "payout", "crescimento_lpa_5a"},
    "PETER_LYNCH_PEG": {"lpa", "crescimento_lpa_5a"},
    "LUCRO_PROJETADO": {"lpa", "crescimento_lpa_5a", "payout"},
    "DCF_FCFF": {
        "receita_liquida", "ebit", "taxa_imposto_efetiva",
        "depreciacao_amortizacao", "capex", "variacao_capital_giro",
        "divida_liquida", "acoes_media_diluida",
    },
    "DCF_FCFE": {
        "fluxo_caixa_operacional", "capex", "captacao_liquida_divida",
        "acoes_media_diluida",
    },
    "LUCRO_RESIDUAL": {"patrimonio_liquido", "lucro_liquido", "acoes_media_diluida", "roe"},
    "MULTIPLOS_PARES": {"receita_liquida", "ebit", "lucro_liquido", "patrimonio_liquido", "divida_liquida"},
}

METODOS_FII = {
    "FII_RENDA": {"rendimento_por_cota", "patrimonio_liquido", "cotas_emitidas"},
    "FII_TIJOLO": {"rendimento_por_cota", "patrimonio_liquido", "cotas_emitidas", "vacancia_fisica", "walt", "noi"},
    "FII_PAPEL_CRI": {"rendimento_por_cota", "patrimonio_liquido", "cotas_emitidas", "ltv", "inadimplencia", "indexadores_carteira"},
}


def _id(*partes) -> str:
    return sha256("|".join(str(p) for p in partes).encode("utf-8")).hexdigest()


def _texto(valor) -> str:
    bruto = str(valor or "").strip().upper()
    return " ".join(
        "".join(c for c in unicodedata.normalize("NFD", bruto) if unicodedata.category(c) != "Mn").split()
    )


def _numero(valor):
    if valor is None or isinstance(valor, bool):
        return None
    texto_numero = str(valor).strip().replace(" ", "")
    if not texto_numero or texto_numero in {"-", "--"}:
        return None
    if "," in texto_numero and "." in texto_numero:
        texto_numero = texto_numero.replace(".", "").replace(",", ".")
    else:
        texto_numero = texto_numero.replace(",", ".")
    try:
        return float(texto_numero)
    except (TypeError, ValueError):
        return None


def _data(valor):
    try:
        return date.fromisoformat(str(valor or "")[:10])
    except ValueError:
        return None


def _metrica(conta: str, descricao: str, demonstracao: str | None = None):
    texto_desc = _texto(descricao).lower()
    # O plano de contas de instituições financeiras não usa sempre os mesmos
    # códigos das companhias industriais. No BPP de bancos, por exemplo, 2.03
    # é "Provisões" e o patrimônio aparece em 2.07. A descrição oficial deve
    # prevalecer nesses conceitos para impedir um VPA/ROE materialmente errado.
    for termos, metrica in DESCRICOES:
        if metrica in {"lpa_basico", "lpa_diluido"} and demonstracao not in {None, "DRE"}:
            continue
        if all(termo in texto_desc for termo in termos):
            return metrica
    if conta == "2.03" and "patrimonio liquido" not in texto_desc:
        return None
    if conta in CONTAS_EXATAS:
        return CONTAS_EXATAS[conta]
    if conta.startswith("3.99.01"):
        return "lpa_basico"
    if conta.startswith("3.99.02"):
        return "lpa_diluido"
    return None


def _escala(linha, metrica):
    escala = _texto(linha.get("ESCALA_MOEDA"))
    if metrica in {"lpa_basico", "lpa_diluido"}:
        return 1.0
    if "MILHAO" in escala or "MILHOES" in escala:
        return 1_000_000.0
    if "MIL" in escala:
        return 1000.0
    return 1.0


def _escala_quantidade(linha):
    """Aplica somente a escala explicitamente declarada pela CVM.

    A composição de capital pode vir em milhares ou em unidades. Não usamos
    Yahoo para inferir ou corrigir a escala: ele é apenas uma fonte de
    comparação complementar.
    """
    escala = _texto(linha.get("ESCALA_QTD") or linha.get("ESCALA_MOEDA"))
    if "MILHAO" in escala or "MILHOES" in escala:
        return 1_000_000.0
    if "MIL" in escala:
        return 1_000.0
    return 1.0


# Métricas de quantidade de ações da "Composição do Capital Social" (DFP/ITR).
_METRICAS_CAPITAL = (
    "acoes_ordinarias",
    "acoes_preferenciais",
    "acoes_emitidas",
    "acoes_tesouraria",
    "acoes_circulacao_ex_tesouraria",
)


def _corrigir_escala_capital(fatos_por_chave, patrimonio_referencia=None):
    """Converte para unidades as quantidades de ações que vieram em milhares.

    O CSV de composição de capital da CVM não traz nenhuma coluna de escala:
    cada empresa informa a quantidade na unidade que quiser. BB, Petrobras e
    Bradesco informam em unidades; Itaú, Ambev, Vale e Santander informam em
    milhares. Sem esta correção, a quantidade gravada fica ~1000x menor que a
    real e o DCF divide o valor da empresa por um número 1000x menor (preço
    por ação absurdo, como R$ 31.122,49 para o ITUB4).

    Sinal primário, do próprio lote extraído: lucro líquido / LPA diluído
    aproxima a média ponderada de ações do período. Se a quantidade informada
    está de 100x a 10000x abaixo desse implícito, ela estava em milhares e as
    cinco métricas de capital do período são multiplicadas por 1000. A banda
    é segura contra desdobramentos (fatores de até 10:1) e contra
    reestruturações (ex.: Azul, razão 0,26, não é tocada). Quando lucro e LPA
    existem, esse sinal decide sozinho — o fallback abaixo nunca o sobrepõe.

    Fallback, só quando lucro ou LPA falta/é zero no lote (SANB4 e CSUD3
    trazem LPA 0 na própria DRE da CVM; CEEB3 nem tem demonstração
    consolidada): o VPA implícito bruto, patrimônio líquido do período /
    quantidade ex-tesouraria informada. Se ele está entre R$ 1.000 e
    R$ 500.000, a quantidade estava em milhares: corrigida, o VPA cai para
    R$ 1–500, faixa plausível. Abaixo de R$ 1.000 pode ser VPA real alto com
    quantidade já em unidades (no DFP 2025, companhias em unidades com sinal
    primário válido chegam a ~R$ 400); acima de R$ 500.000 nem a correção
    torna o VPA plausível (escala de milhões ou pouquíssimas ações — não
    chutamos). PL negativo ou zero não decide. Sem PL consolidado no lote,
    ``patrimonio_referencia`` traz o PL da demonstração individual do mesmo
    ZIP, usado só como referência de magnitude, nunca persistido como fato.

    Limitação restante, conhecida: companhia em milhares com VPA real abaixo
    de R$ 1 (VPA bruto < 1.000) e sem lucro/LPA continua como veio.
    """
    patrimonio_referencia = patrimonio_referencia or {}
    por_fim = {}
    for (fim, metrica), fato in fatos_por_chave.items():
        if metrica in _METRICAS_CAPITAL or metrica in (
            "lucro_liquido",
            "lpa_diluido",
            "lpa_basico",
            "patrimonio_liquido",
        ):
            por_fim.setdefault(fim, {})[metrica] = fato
    for fim, fatos in por_fim.items():
        quantidade = fatos.get("acoes_circulacao_ex_tesouraria", {}).get("valor")
        if not quantidade or quantidade <= 0:
            continue
        lucro = fatos.get("lucro_liquido", {}).get("valor")
        lpa = (
            fatos.get("lpa_diluido", {}).get("valor")
            or fatos.get("lpa_basico", {}).get("valor")
        )
        corrigir = False
        if lucro and lpa:
            try:
                razao = abs(lucro / lpa) / quantidade
            except (TypeError, ValueError, ZeroDivisionError):
                razao = None
            corrigir = razao is not None and 100 <= razao <= 10000
        else:
            patrimonio = fatos.get("patrimonio_liquido", {}).get("valor")
            if not patrimonio:
                patrimonio = patrimonio_referencia.get(fim)
            if patrimonio and patrimonio > 0:
                vpa_bruto = patrimonio / quantidade
                corrigir = 1000 <= vpa_bruto <= 500_000
        if corrigir:
            for metrica in _METRICAS_CAPITAL:
                fato = fatos.get(metrica)
                if fato is not None and fato.get("valor"):
                    fato["valor"] = fato["valor"] * 1000


def _patrimonio_individual_referencia(pacote, documento, ano, cnpj_alvo):
    """PL da demonstração individual do ZIP, só p/ magnitude (não persiste).

    Companhias sem demonstração consolidada (ex.: CEEB3, ASAI3) só têm o
    BPP_ind no pacote. O valor serve apenas de referência para o fallback
    de escala de ``_corrigir_escala_capital``; esta referência em si não é
    persistida (o fato de PL individual, quando existe, vem do fallback
    restrito de ``_preencher_com_individual``).
    """
    nome_alvo = f"{documento.lower()}_cia_aberta_bpp_ind_{ano}.csv"
    nomes = {nome.lower(): nome for nome in pacote.namelist()}
    if nome_alvo not in nomes:
        return {}
    referencia = {}
    with pacote.open(nomes[nome_alvo]) as arquivo:
        leitor = csv.DictReader(
            io.TextIOWrapper(arquivo, encoding="latin1"), delimiter=";",
        )
        for linha in leitor:
            if normalizar_cnpj(linha.get("CNPJ_CIA")) != cnpj_alvo:
                continue
            if _texto(linha.get("ORDEM_EXERC")) not in {"ULTIMO", ""}:
                continue
            descricao = _texto(linha.get("DS_CONTA"))
            if not descricao.startswith("PATRIMONIO LIQUIDO"):
                continue
            if "NAO CONTROLADORES" in descricao:
                continue
            fim = _data(linha.get("DT_FIM_EXERC") or linha.get("DT_REFER"))
            valor = _numero(linha.get("VL_CONTA"))
            if not fim or valor is None:
                continue
            valor *= _escala(linha, "patrimonio_liquido")
            prioridade = 10
            if "CONSOLIDADO" in descricao:
                prioridade = 20
            if "ATRIBUIDO AO CONTROLADOR" in descricao:
                prioridade = 30
            if valor != 0:
                prioridade += 1
            anterior = referencia.get(fim)
            if anterior is None or prioridade >= anterior[0]:
                referencia[fim] = (prioridade, valor)
    return {fim: valor for fim, (_, valor) in referencia.items()}


def _arquivos_demonstracoes(pacote, documento, ano):
    prefixo = documento.lower() + "_cia_aberta_"
    demonstracoes = ("BPA_con", "BPP_con", "DRE_con", "DFC_MI_con", "DFC_MD_con")
    alvos = {f"{prefixo}{dem}_{ano}.csv".lower() for dem in demonstracoes}
    return [nome for nome in pacote.namelist() if nome.lower() in alvos]


# Métricas que a demonstração individual pode preencher quando a
# consolidada está ausente ou zerada no arquivo da CVM. É um conjunto
# deliberadamente estreito: o lucro individual da controladora (método de
# equivalência patrimonial) é o lucro atribuído aos controladores, o LPA
# individual usa as mesmas ações e o PL individual é o PL do controlador —
# os três conceitos que valuation consome. Receita, EBIT, caixa etc.
# individuais NÃO substituem os consolidados.
_METRICAS_FALLBACK_INDIVIDUAL = {
    "lucro_liquido", "lpa_basico", "lpa_diluido", "patrimonio_liquido",
}


def _arquivos_individuais(pacote, documento, ano):
    prefixo = documento.lower() + "_cia_aberta_"
    alvos = {f"{prefixo}{dem}_ind_{ano}.csv".lower() for dem in ("BPP", "DRE")}
    return [nome for nome in pacote.namelist() if nome.lower() in alvos]


def _ler_demonstracoes(pacote, arquivos, ticker, cnpj_alvo, documento, ano,
                       escopo, metricas_permitidas=None):
    """Lê linhas de demonstrações (con ou ind) com a regra de prioridade.

    Prioridade: conta exata/3.99 vale 2, descrição vale 1; valor não-zero
    vale +10; PL/lucro atribuídos ao controlador valem +20 — mas SOMENTE
    com valor não-zero. Antes, uma linha atribuída zerada (3.11.01 = 0,
    como a CVM publica para CSUD3/SBSP3/RSUL4/SEER3) tinha prioridade
    1+20=21 e vencia o lucro consolidado real da 3.11 (2+10=12),
    gravando lucro_liquido = 0. Regra geral que fecha a classe do erro:
    valor zero nunca sobrescreve valor não-zero da mesma métrica/período,
    e valor não-zero sempre sobrescreve zero. Lucro genuinamente zero
    (todas as linhas zero) continua zero.
    """
    fatos_por_chave = {}
    for nome in arquivos:
        demonstracao = re.search(r"_(BPA|BPP|DRE|DFC_MI|DFC_MD)_(?:con|ind)_", nome, re.I)
        demonstracao = demonstracao.group(1).upper() if demonstracao else "OUTRA"
        with pacote.open(nome) as arquivo:
            leitor = csv.DictReader(io.TextIOWrapper(arquivo, encoding="latin1"), delimiter=";")
            for linha in leitor:
                if normalizar_cnpj(linha.get("CNPJ_CIA")) != cnpj_alvo:
                    continue
                if _texto(linha.get("ORDEM_EXERC")) not in {"ULTIMO", ""}:
                    continue
                fim = _data(linha.get("DT_FIM_EXERC") or linha.get("DT_REFER"))
                inicio = _data(linha.get("DT_INI_EXERC"))
                if not fim:
                    continue
                conta = str(linha.get("CD_CONTA") or "").strip()
                descricao = linha.get("DS_CONTA") or ""
                metrica = _metrica(conta, descricao, demonstracao)
                descricao_normalizada = _texto(descricao)
                if (escopo == "INDIVIDUAL" and demonstracao == "BPP"
                        and descricao_normalizada.startswith("PATRIMONIO LIQUIDO")
                        and "NAO CONTROLADOR" not in descricao_normalizada):
                    # No BPP individual o PL aparece como "Patrimônio
                    # Líquido" simples, em conta variável (2.03, 2.05,
                    # 2.07 conforme o plano) — _metrica não o reconhece.
                    metrica = "patrimonio_liquido"
                if metricas_permitidas is not None and metrica not in metricas_permitidas:
                    continue
                valor = _numero(linha.get("VL_CONTA"))
                if not metrica or valor is None:
                    continue
                valor *= _escala(linha, metrica)
                if metrica in {"capex", "depreciacao_amortizacao"}:
                    valor = abs(valor)
                periodicidade = "ANUAL" if documento == "DFP" else "TRIMESTRAL"
                chave = (fim, metrica)
                prioridade = 2 if conta in CONTAS_EXATAS or conta.startswith("3.99") else 1
                if valor != 0:
                    prioridade += 10
                    if metrica == "patrimonio_liquido" and "ATRIBUIDO AO CONTROLADOR" in descricao_normalizada:
                        prioridade += 20
                    if (metrica == "lucro_liquido"
                            and "ATRIBUIDO" in descricao_normalizada
                            and "CONTROLADORA" in descricao_normalizada
                            and "NAO CONTROLADOR" not in descricao_normalizada):
                        # O LPA pertence aos acionistas da controladora.
                        # Usar o lucro consolidado (3.11) inclui não
                        # controladores e distorce ações médias, VPA, ROE
                        # e múltiplos. Vale para 3.11.01 e também para o
                        # plano bancário (BPAC11: 3.09.01). Só com valor
                        # real: linha atribuída zerada não vence a 3.11.
                        prioridade += 20
                anterior = fatos_por_chave.get(chave)
                if anterior is not None:
                    if anterior["valor"] != 0 and valor == 0:
                        continue
                    if (valor == 0 or anterior["valor"] != 0) and \
                            anterior.get("_prioridade", 0) > prioridade:
                        continue
                fatos_por_chave[chave] = {
                    "identificador": _id(ticker, documento, fim, metrica, "CVM"),
                    "ticker": ticker, "cnpj": cnpj_alvo, "classe": "ACAO",
                    "periodo_inicio": inicio, "periodo_fim": fim, "exercicio": fim.year,
                    "periodicidade": periodicidade, "documento": documento,
                    "escopo": escopo, "demonstracao": demonstracao,
                    "conta_codigo": conta, "metrica": metrica, "valor": valor,
                    "unidade": "BRL_ACAO" if metrica.startswith("lpa_") else "BRL",
                    "moeda": "BRL", "fonte": "CVM_DADOS_ABERTOS",
                    "qualidade_fonte": "OFICIAL", "url_origem": URL_CVM[documento].format(ano=ano),
                    "_prioridade": prioridade,
                }
    return fatos_por_chave


def _preencher_com_individual(fatos_por_chave, fatos_individuais):
    """Preenche lucro/LPA/PL ausentes ou zerados no consolidado.

    Casos reais no DFP da CVM (verificado 2026-12-11): MDNE3, RECV3,
    VIVT3 e WIZC3 publicam as linhas 3.99* consolidadas zeradas e o LPA
    real só nos filhos ON da DRE individual; BPAC11 idem (LPA genérico
    individual); TIMS3 publica DRE/BPP consolidados inteiramente zerados
    em 2024/2025 com o individual real; ABCB4 só publica demonstração
    individual em 2024/2025. O individual NUNCA sobrescreve valor
    consolidado não-zero (o lucro/PL individual diferem do consolidado
    quando há não controladores) e valor individual zero não preenche
    nada (CSUD3/ABCB4: LPA é 0 nas duas demonstrações e continua 0 —
    não se inventa LPA). O fato preenchido carrega escopo INDIVIDUAL.
    """
    for chave, fato in fatos_individuais.items():
        if fato["valor"] == 0:
            continue
        anterior = fatos_por_chave.get(chave)
        if anterior is None or anterior["valor"] == 0:
            fatos_por_chave[chave] = fato
    return fatos_por_chave


def extrair_demonstracoes_cvm(conteudo, ticker, cnpj, documento, ano):
    """Extrai fatos oficiais de um único emissor a partir de um ZIP CVM."""
    cnpj_alvo = normalizar_cnpj(cnpj)
    with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
        arquivos = _arquivos_demonstracoes(pacote, documento, ano)
        arquivos_ind = _arquivos_individuais(pacote, documento, ano)
        if not arquivos and not arquivos_ind:
            raise ValueError("zip_sem_demonstracoes_consolidadas")
        fatos_por_chave = _ler_demonstracoes(
            pacote, arquivos, ticker, cnpj_alvo, documento, ano, "CONSOLIDADO",
        )
        if arquivos_ind:
            fatos_individuais = _ler_demonstracoes(
                pacote, arquivos_ind, ticker, cnpj_alvo, documento, ano,
                "INDIVIDUAL", metricas_permitidas=_METRICAS_FALLBACK_INDIVIDUAL,
            )
            _preencher_com_individual(fatos_por_chave, fatos_individuais)
        # Composição de capital é uma fonte oficial separada da DRE.
        nome_capital = f"{documento.lower()}_cia_aberta_composicao_capital_{ano}.csv"
        nomes = {nome.lower(): nome for nome in pacote.namelist()}
        if nome_capital in nomes:
            with pacote.open(nomes[nome_capital]) as arquivo:
                leitor = csv.DictReader(io.TextIOWrapper(arquivo, encoding="latin1"), delimiter=";")
                for linha in leitor:
                    if normalizar_cnpj(linha.get("CNPJ_CIA")) != cnpj_alvo:
                        continue
                    fim = _data(linha.get("DT_REFER"))
                    if not fim:
                        continue
                    campos = {
                        "acoes_ordinarias": "QT_ACAO_ORDIN_CAP_INTEGR",
                        "acoes_preferenciais": "QT_ACAO_PREF_CAP_INTEGR",
                        "acoes_emitidas": "QT_ACAO_TOTAL_CAP_INTEGR",
                        "acoes_tesouraria": "QT_ACAO_TOTAL_TESOURO",
                    }
                    escala_quantidade = _escala_quantidade(linha)
                    valores = {
                        k: (_numero(linha.get(v)) * escala_quantidade
                            if _numero(linha.get(v)) is not None else None)
                        for k, v in campos.items()
                    }
                    total, tesouraria = valores["acoes_emitidas"], valores["acoes_tesouraria"]
                    if total is not None and tesouraria is not None and total >= tesouraria:
                        valores["acoes_circulacao_ex_tesouraria"] = total - tesouraria
                    for metrica, valor in valores.items():
                        if valor is None or valor < 0:
                            continue
                        chave = (fim, metrica)
                        versao = _numero(linha.get("VERSAO")) or 0
                        if fatos_por_chave.get(chave, {}).get("_prioridade", -1) > versao:
                            continue
                        fatos_por_chave[chave] = {
                            "identificador": _id(ticker, documento, fim, metrica, "CVM"),
                            "ticker": ticker, "cnpj": cnpj_alvo, "classe": "ACAO",
                            "periodo_inicio": None, "periodo_fim": fim, "exercicio": fim.year,
                            "periodicidade": "ANUAL" if documento == "DFP" else "TRIMESTRAL",
                            "documento": documento, "escopo": "CONSOLIDADO",
                            "demonstracao": "COMPOSICAO_CAPITAL", "conta_codigo": campos.get(metrica),
                            "metrica": metrica, "valor": valor, "unidade": "ACOES",
                            "moeda": "BRL", "fonte": "CVM_DADOS_ABERTOS",
                            "qualidade_fonte": "DERIVADO" if metrica == "acoes_circulacao_ex_tesouraria" else "OFICIAL",
                            "url_origem": URL_CVM[documento].format(ano=ano), "_prioridade": versao,
                        }
        # Sem PL consolidado em algum período com capital, o PL individual
        # do mesmo ZIP serve de referência de magnitude ao fallback de
        # escala (não é persistido). Ver _corrigir_escala_capital.
        patrimonio_referencia = {}
        periodos_capital = {
            fim for (fim, metrica) in fatos_por_chave
            if metrica == "acoes_circulacao_ex_tesouraria"
        }
        if any(
            (fim, "patrimonio_liquido") not in fatos_por_chave
            for fim in periodos_capital
        ):
            patrimonio_referencia = _patrimonio_individual_referencia(
                pacote, documento, ano, cnpj_alvo,
            )
    # A composição de capital da CVM não traz escala: corrige as quantidades
    # que vieram em milhares antes de persistir (ver _corrigir_escala_capital).
    _corrigir_escala_capital(fatos_por_chave, patrimonio_referencia)
    fatos = []
    for fato in fatos_por_chave.values():
        fato.pop("_prioridade", None)
        fatos.append(fato)
    return fatos


def _fato(ticker, classe, periodo, metrica, valor, unidade, entradas, periodicidade="ANUAL"):
    return {
        "identificador": _id(ticker, periodo, metrica, "formula-v1"),
        "ticker": ticker, "classe": classe, "periodo_fim": periodo,
        "exercicio": periodo.year, "periodicidade": periodicidade,
        "indicador": metrica, "valor": valor, "unidade": unidade,
        "formula_versao": "fundamentos-v1", "entradas": entradas,
        "qualidade": "DERIVADO",
    }


def derivar_indicadores(ticker, classe, fundamentos, proventos=None, eventos=None,
                        permitir_vpa=True):
    """Deriva indicadores anuais a partir dos fundamentos do lote.

    ``permitir_vpa`` carrega o nível do VPA decidido por
    ``_elegibilidade_vpa`` (ponto único de decisão, o mesmo que alimenta o
    ``limpar_vpa_tickers`` da persistência):

    - ``True``/``"TICKER"``: ticker único do CNPJ — VPA como sempre foi,
      PL / ações ex-tesouraria, entradas com origem ``COMPOSICAO_CAPITAL``.
    - ``"EMPRESA"``: multi-classe com total da empresa oficialmente
      confirmado — o mesmo PL / total ex-tesouraria vale para todos os
      tickers da empresa, rotulado nas entradas com origem
      ``COMPOSICAO_CAPITAL_EMPRESA`` e ``nivel="EMPRESA"`` para o
      consumidor distinguir do VPA por ticker.
    - ``False``/``None``: nem ticker único nem total oficial confirmado —
      nenhum VPA é derivado.
    """
    vpa_empresa = permitir_vpa == "EMPRESA"
    vpa_permitido = vpa_empresa or permitir_vpa is True or permitir_vpa == "TICKER"
    por_periodo = defaultdict(dict)
    for item in fundamentos:
        if item["periodicidade"] == "ANUAL":
            por_periodo[item["periodo_fim"]][item["metrica"]] = float(item["valor"])
    proventos_ano = defaultdict(float)
    for evento in proventos or []:
        proventos_ano[evento["data_ex"].year] += float(evento["valor_unitario"])
    indicadores = []
    periodos = sorted(por_periodo)
    capitais = {}
    lpas = []
    desdobramentos = sorted(
        (evento["data_referencia"], float(evento["fator"]))
        for evento in (eventos or [])
        if evento.get("tipo") == "DESDOBRAMENTO_OU_GRUPAMENTO"
        and float(evento.get("fator") or 0) > 0
    )
    for periodo in periodos:
        m = por_periodo[periodo]
        lucro = m.get("lucro_liquido")
        lpa = m.get("lpa_diluido") or m.get("lpa_basico")
        if lpa is not None:
            fator_posterior = 1.0
            for data_evento, fator in desdobramentos:
                if data_evento > periodo:
                    fator_posterior *= fator
            if fator_posterior != 1.0:
                lpa /= fator_posterior
        if lpa is not None:
            indicadores.append(_fato(ticker, classe, periodo, "lpa", lpa, "BRL_ACAO", {"origem": "DRE_CVM"}))
            lpas.append((periodo, lpa))
        acoes = (lucro / lpa) if lucro is not None and lpa not in {None, 0} else None
        if acoes and acoes > 0:
            indicadores.append(_fato(ticker, classe, periodo, "acoes_media_diluida", acoes, "ACOES", {"lucro_liquido": lucro, "lpa": lpa}))
        patrimonio = m.get("patrimonio_liquido")
        quantidade = m.get("acoes_circulacao_ex_tesouraria")
        from services.capital_emissor import escala_suspeita
        if (vpa_permitido and patrimonio is not None and quantidade and quantidade > 0
                and not escala_suspeita(quantidade,lucro,lpa,patrimonio)):
            fator_posterior = 1.0
            for data_evento, fator in desdobramentos:
                if data_evento > periodo:
                    fator_posterior *= fator
            quantidade *= fator_posterior
            entradas = {"patrimonio_liquido": patrimonio, "acoes": quantidade,
                        "origem": "COMPOSICAO_CAPITAL_EMPRESA" if vpa_empresa else "COMPOSICAO_CAPITAL"}
            if vpa_empresa:
                entradas["nivel"] = "EMPRESA"
            indicadores.append(_fato(ticker, classe, periodo, "vpa", patrimonio / quantidade, "BRL_ACAO", entradas))
        elif vpa_permitido and patrimonio is not None and acoes and not quantidade:
            entradas = {"patrimonio_liquido": patrimonio, "acoes": acoes, "origem": "ESTIMATIVA_ACOES_MEDIA_DILUIDA"}
            if vpa_empresa:
                entradas["nivel"] = "EMPRESA"
            indicadores.append(_fato(ticker, classe, periodo, "vpa", patrimonio / acoes, "BRL_ACAO", entradas))
        if patrimonio not in {None, 0} and lucro is not None:
            indicadores.append(_fato(ticker, classe, periodo, "roe", lucro / patrimonio, "FRACAO", {"lucro_liquido": lucro, "patrimonio_liquido": patrimonio}))
        imposto, antes = m.get("impostos_sobre_lucro"), m.get("lucro_antes_impostos")
        if imposto is not None and antes not in {None, 0}:
            taxa = min(1.0, max(0.0, abs(imposto / antes)))
            indicadores.append(_fato(ticker, classe, periodo, "taxa_imposto_efetiva", taxa, "FRACAO", {"impostos": imposto, "lucro_antes_impostos": antes}))
        curto, longo = m.get("divida_curto_prazo"), m.get("divida_longo_prazo")
        caixa = m.get("caixa_equivalentes")
        if curto is not None and longo is not None and caixa is not None:
            divida = curto + longo
            indicadores.append(_fato(ticker, classe, periodo, "divida_liquida", divida - caixa, "BRL", {"divida_bruta": divida, "caixa": caixa}))
        if m.get("captacao_divida") is not None and m.get("amortizacao_divida") is not None:
            indicadores.append(_fato(ticker, classe, periodo, "captacao_liquida_divida", abs(m["captacao_divida"]) - abs(m["amortizacao_divida"]), "BRL", {"origem": "DFC"}))
        if m.get("ebit") is not None and m.get("depreciacao_amortizacao") is not None:
            indicadores.append(_fato(ticker, classe, periodo, "ebitda", m["ebit"] + m["depreciacao_amortizacao"], "BRL", {"origem": "EBIT_DA"}))
        if all(m.get(k) is not None for k in ("fluxo_caixa_operacional", "capex", "capex_intangivel")):
            indicadores.append(_fato(ticker, classe, periodo, "fluxo_caixa_livre", m["fluxo_caixa_operacional"] - m["capex"] - abs(m["capex_intangivel"]), "BRL", {"origem": "FCO_CAPEX_IMOBILIZADO_INTANGIVEL"}))
        ac, pc = m.get("ativo_circulante"), m.get("passivo_circulante")
        if ac is not None and pc is not None:
            capitais[periodo] = ac - pc
        dpa = proventos_ano.get(periodo.year)
        if dpa:
            indicadores.append(_fato(ticker, classe, periodo, "dpa", dpa, "BRL_ACAO", {"proventos_eventos": "soma_ano"}))
            if lpa not in {None, 0}:
                indicadores.append(_fato(ticker, classe, periodo, "payout", dpa / lpa, "FRACAO", {"dpa": dpa, "lpa": lpa}))
    for anterior, atual in zip(periodos, periodos[1:]):
        if anterior in capitais and atual in capitais and atual.year == anterior.year + 1:
            indicadores.append(_fato(ticker, classe, atual, "variacao_capital_giro", capitais[atual] - capitais[anterior], "BRL", {"capital_giro_atual": capitais[atual], "capital_giro_anterior": capitais[anterior]}))
    if len(lpas) >= 5 and all(b[0].year == a[0].year + 1 for a, b in zip(lpas, lpas[1:])) and all(v > 0 for _, v in lpas):
        anos = max(1, lpas[-1][0].year - lpas[0][0].year)
        crescimento = (lpas[-1][1] / lpas[0][1]) ** (1 / anos) - 1
        indicadores.append(_fato(ticker, classe, lpas[-1][0], "crescimento_lpa_5a", crescimento, "FRACAO", {"lpa_inicial": lpas[0][1], "lpa_final": lpas[-1][1], "anos": anos}, "PONTUAL"))
    return indicadores


def avaliar_cobertura(ticker, classe, fundamentos, indicadores, setor=None):
    metodos = METODOS_FII if classe == "FII" else METODOS_ACAO
    por_ano = defaultdict(set)
    for item in [*fundamentos, *indicadores]:
        por_ano[item["periodo_fim"].year].add(item.get("metrica") or item.get("indicador"))
    anos = sorted(por_ano)
    anuais = defaultdict(set)
    for item in [*fundamentos, *indicadores]:
        if item.get("periodicidade") == "ANUAL":
            anuais[item["periodo_fim"].year].add(item.get("metrica") or item.get("indicador"))
    if classe == "ACAO":
        anos = sorted(anuais)
    presentes = set().union(*por_ano.values()) if por_ano else set()
    crescimento = next((i.get("valor") for i in reversed(indicadores) if i.get("indicador") == "crescimento_lpa_5a"), None)
    coberturas = []
    setor_financeiro = any(palavra in _texto(setor) for palavra in ("BANCO", "FINANCEIR", "SEGURO"))
    for metodo, necessarios in metodos.items():
        ausentes = sorted(necessarios - presentes)
        if classe == "ACAO":
            for campo in sorted(necessarios & presentes):
                if campo == "crescimento_lpa_5a":
                    if crescimento is None:
                        ausentes.append(campo)
                    continue
                minimo = 4 if campo == "variacao_capital_giro" else 5
                if sum(campo in anuais[ano] for ano in anos[-5:]) < minimo:
                    ausentes.append(campo + "_historico")
            if anos and (len(anos) < 5 or anos[-1] - anos[-5] != 4):
                ausentes.append("cinco_exercicios_consecutivos")
        status = "PRONTO" if not ausentes and len(anos) >= 5 else "PARCIAL" if presentes & necessarios else "INSUFICIENTE"
        observacao = "Dados observados; premissas futuras continuam sendo definidas na Carteira."
        if status == "PRONTO" and metodo in {"GORDON_DDM", "LUCRO_PROJETADO", "DCF_FCFF", "DCF_FCFE", "LUCRO_RESIDUAL"}:
            status = "PREMISSAS_NECESSARIAS"
        if metodo == "PETER_LYNCH_PEG" and crescimento is not None and crescimento <= 0:
            status = "NAO_APLICAVEL"
            observacao = "PEG não interpretável com crescimento não positivo."
        if metodo in {"BAZIN", "DIVIDENDOS_PRECO_TETO", "GORDON_DDM"} and status in {"PRONTO", "PREMISSAS_NECESSARIAS"}:
            status = "PARCIAL"
            ausentes.append("conciliacao_oficial_proventos")
        if setor_financeiro and metodo == "DCF_FCFF":
            status = "NAO_APLICAVEL"
            observacao = "FCFF tradicional não é recomendado para instituições financeiras; usar FCFE, lucro residual ou dividendos."
        if metodo == "MULTIPLOS_PARES":
            if status == "PRONTO":
                status = "PARCIAL"
            ausentes.append("universo_pares_setoriais")
        coberturas.append({
            "identificador": _id(ticker, classe, metodo), "chave": f"{ticker}|{classe}|{metodo}",
            "ticker": ticker, "classe": classe, "metodo": metodo, "status": status,
            "anos_disponiveis": len(anos), "periodo_inicial": date(min(anos), 1, 1) if anos else None,
            "periodo_final": date(max(anos), 12, 31) if anos else None,
            "campos_presentes": sorted(necessarios & presentes), "campos_ausentes": ausentes,
            "observacao": observacao,
        })
    return coberturas


def _persistir(sessao, fundamentos, indicadores, coberturas, limpar_vpa_tickers=()):
    # Corrige fatos antigos que foram classificados como LPA por uma descrição
    # semelhante dentro da DFC. LPA é uma linha da DRE; preserva todo o resto
    # do grupo consolidado e só remove o falso positivo antes do novo upsert.
    tickers = sorted({f["ticker"] for f in fundamentos if f.get("classe") == "ACAO"})
    if tickers:
        sessao.execute(text("""
            UPDATE fundamentos_periodos p
               SET itens = COALESCE((
                    SELECT jsonb_object_agg(chave, valor)
                    FROM jsonb_each(p.itens) AS fato(chave,valor)
                    WHERE NOT (
                        valor->>'metrica' IN ('lpa_basico','lpa_diluido')
                        AND COALESCE(valor->>'demonstracao','') <> 'DRE'
                    )
               ), '{}'::jsonb), atualizado_em=NOW()
             WHERE p.camada='fundamentos' AND p.classe='ACAO'
               AND p.ticker=ANY(:tickers)
        """), {"tickers": tickers})
    # A composição publicada pela CVM confirma o total do emissor. Ticker
    # único tem VPA por ticker; multi-classe com total oficial confirmado
    # tem VPA da empresa (mesmo valor para todos os tickers, rotulado).
    # Sem nenhuma das duas confirmações, o VPA não é determinável sem supor
    # uma divisão: remove apenas o derivado inelegível; fatos brutos, LPA e
    # todo o histórico permanecem.
    if limpar_vpa_tickers:
        sessao.execute(text("""
            UPDATE fundamentos_periodos p
               SET itens = COALESCE((
                    SELECT jsonb_object_agg(chave, valor)
                    FROM jsonb_each(p.itens) AS fato(chave,valor)
                    WHERE COALESCE(valor->>'indicador','') <> 'vpa'
               ), '{}'::jsonb), atualizado_em=NOW()
             WHERE p.camada='indicadores' AND p.classe='ACAO'
               AND p.ticker=ANY(:tickers)
        """), {"tickers": sorted(set(limpar_vpa_tickers))})
    from services.fundamentos_consolidados import persistir_grupos
    persistir_grupos(sessao, fundamentos, indicadores)
    from services.capital_emissor import persistir_observacoes
    persistir_observacoes(sessao, fundamentos)
    for item in coberturas:
        parametros = {
            **item,
            "presentes_json": json.dumps(item.get("campos_presentes") or [], ensure_ascii=False),
            "ausentes_json": json.dumps(item.get("campos_ausentes") or [], ensure_ascii=False),
        }
        sessao.execute(text("""
            INSERT INTO cobertura_valuation_ativos
              (ticker,classe,metodo,status,anos_disponiveis,periodo_inicial,periodo_final,campos_presentes,campos_ausentes,observacao)
            VALUES
              (:ticker,:classe,:metodo,:status,:anos_disponiveis,:periodo_inicial,:periodo_final,
               CAST(:presentes_json AS JSONB),CAST(:ausentes_json AS JSONB),:observacao)
            ON CONFLICT (ticker,classe,metodo) DO UPDATE SET status=EXCLUDED.status,
              anos_disponiveis=EXCLUDED.anos_disponiveis,periodo_inicial=EXCLUDED.periodo_inicial,
              periodo_final=EXCLUDED.periodo_final,campos_presentes=EXCLUDED.campos_presentes,
              campos_ausentes=EXCLUDED.campos_ausentes,observacao=EXCLUDED.observacao,atualizado_em=NOW()
        """), parametros)


def _cadastro_ativo(sessao, ticker):
    from services.cadastro_cnpj_oficial import consultar_ticker
    oficial = consultar_ticker(sessao, ticker)
    if oficial:
        return dict(oficial, classe="ACAO")
    # Catálogo oficial também cobre ativos ainda não presentes na tabela legada.
    linha = sessao.execute(text("""
        SELECT ticker, cnpj, classe, setor FROM (
            SELECT ticker, regexp_replace(cnpj,'[^0-9]','','g') AS cnpj,
                   CASE WHEN tipo::text ILIKE '%FII%' THEN 'FII' ELSE 'ACAO' END AS classe,
                   setor, 0 AS prioridade
            FROM ativos_catalogo WHERE UPPER(ticker)=:ticker
            UNION ALL
            SELECT ticker, regexp_replace(cnpj,'[^0-9]','','g'),
                   CASE WHEN tipo::text ILIKE '%FII%' THEN 'FII' ELSE 'ACAO' END,
                   NULL, 1
            FROM ativos WHERE UPPER(ticker)=:ticker
        ) cadastro WHERE length(cnpj)=14 ORDER BY prioridade LIMIT 1
    """), {"ticker": ticker}).mappings().first()
    if not linha:
        raise ValueError("ativo_sem_cnpj_cadastrado")
    return dict(linha)


def _elegibilidade_vpa(session_factory, cadastro):
    """Nível do VPA permitido para o CNPJ: "TICKER", "EMPRESA" ou None.

    Ponto único de decisão: o retorno alimenta tanto o ``permitir_vpa`` de
    ``derivar_indicadores`` quanto o ``limpar_vpa_tickers`` de
    ``_persistir``, para derivação e limpeza nunca divergirem.

    - CNPJ com uma única ação listada conhecida: VPA por ticker, como
      sempre foi.
    - CNPJ multi-classe (ON/PN/Units) com o total da empresa oficialmente
      confirmado em ``capital_social_emissores`` (qualidade
      ``CVM_OFICIAL_TOTAL`` ou ``CONCILIADO_OFICIAL``, o mesmo critério de
      ``obter_capital``/``company_shares``): VPA da empresa — PL / total
      ex-tesouraria da composição, o mesmo valor para todos os tickers,
      rotulado como da empresa nas entradas do fato. Regra confirmada pelo
      usuário em 2026-12-11; antes, multi-classe simplesmente não tinha
      VPA. O total NÃO é repartido entre tickers: nenhum VPA por classe é
      inventado.
    - Sem ticker único e sem total oficial confirmado (ou sem conseguir
      confirmar): None — nenhum VPA é derivado e o derivado inelegível
      existente é apagado na persistência, como antes.
    """
    if cadastro.get("classe") != "ACAO":
        return "TICKER"
    sessao = None
    try:
        sessao = session_factory()
        linha = sessao.execute(text("""
            SELECT
              (SELECT count(DISTINCT ticker)
                 FROM cadastro_cnpj_acoes
                WHERE cnpj=:cnpj) AS tickers,
              EXISTS (
                SELECT 1
                  FROM capital_social_emissores
                 WHERE cnpj=:cnpj
                   AND qualidade IN ('CVM_OFICIAL_TOTAL','CONCILIADO_OFICIAL')
                   AND emitidas > 0
              ) AS total_oficial
        """), {"cnpj": cadastro["cnpj"]}).mappings().first()
        if not linha:
            return None
        if linha["tickers"] == 1:
            return "TICKER"
        if linha["tickers"] > 1 and linha["total_oficial"]:
            return "EMPRESA"
        return None
    except Exception:
        # Sem confirmação, a regra é não fabricar um VPA por ação.
        return None
    finally:
        if sessao is not None:
            sessao.close()


def coletar_fundamentos_valuation(ticker, anos=5, planilha=None, session_factory=None,
                                  http_get=None, ticker_factory=None, hoje=None, identidade_resolver=None,
                                  espelhar_planilha=True):
    ticker = str(ticker or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4,10}", ticker):
        raise ValueError("ticker_invalido")
    anos = max(3, min(int(anos), 5))
    hoje = hoje or date.today()
    obter = http_get or requests.get
    if session_factory is None:
        from atualizador_documentos import SessionDB
        session_factory = SessionDB
    sessao = session_factory()
    try:
        try:
            cadastro = _cadastro_ativo(sessao, ticker)
        except ValueError:
            cadastro = None
    finally:
        sessao.close()

    fundamentos = []
    falhas = []
    if cadastro is None or (cadastro["classe"] == "ACAO" and not cadastro.get("fonte")):
        if identidade_resolver is None:
            from services.identidade_fundamentos_acoes import IdentidadeFCA
            identidade_resolver = IdentidadeFCA(http_get=obter, ano=hoje.year)
        oficial = identidade_resolver(ticker)
        if oficial:
            if cadastro and cadastro["cnpj"] != oficial["cnpj"]:
                print(f"Identidade {ticker}: divergência cadastral; FCA oficial selecionado")
            cadastro = oficial
        elif getattr(identidade_resolver, "falha", None):
            falhas.append({"fonte": "FCA", "ano": hoje.year, "erro": identidade_resolver.falha})
    if cadastro is None:
        raise ValueError("ativo_sem_cnpj_confirmado")
    if cadastro["classe"] == "ACAO":
        from services.cadastro_cnpj_oficial import cnpj_valido
        if not cnpj_valido(cadastro["cnpj"]):
            raise ValueError("cnpj_invalido_aguardando_confirmacao_oficial")
    if cadastro["classe"] == "ACAO":
        anos_dfp = list(range(hoje.year - anos, hoje.year))
        for ano in anos_dfp:
            url = URL_CVM["DFP"].format(ano=ano)
            try:
                resposta = obter(url, timeout=90)
                if getattr(resposta, "status_code", None) != 200:
                    raise RuntimeError(f"HTTP_{getattr(resposta, 'status_code', 'SEM_STATUS')}")
                fundamentos.extend(extrair_demonstracoes_cvm(resposta.content, ticker, cadastro["cnpj"], "DFP", ano))
            except Exception as exc:
                falhas.append({"fonte": "DFP", "ano": ano, "erro": type(exc).__name__})
        for ano in (hoje.year,):
            try:
                url = URL_CVM["ITR"].format(ano=ano)
                resposta = obter(url, timeout=90)
                if getattr(resposta, "status_code", None) != 200:
                    raise RuntimeError(f"HTTP_{getattr(resposta, 'status_code', 'SEM_STATUS')}")
                fundamentos.extend(f for f in extrair_demonstracoes_cvm(resposta.content, ticker, cadastro["cnpj"], "ITR", ano) if f["periodo_fim"].year == hoje.year)
            except Exception as exc:
                falhas.append({"fonte": "ITR", "ano": ano, "erro": type(exc).__name__})
    else:
        # O coletor legado já conhece as mudanças de cabeçalhos dos informes.
        from pipeline_dados.coletor_fiis import _ler_zip_informes, _float_cvm
        for ano in range(hoje.year - anos + 1, hoje.year + 1):
            try:
                resposta = obter(URL_CVM["FII_MENSAL"].format(ano=ano), timeout=90)
                if getattr(resposta, "status_code", None) != 200:
                    raise RuntimeError(f"HTTP_{getattr(resposta, 'status_code', 'SEM_STATUS')}")
                dados = _ler_zip_informes(resposta.content) or {}
                for (cnpj, referencia), metricas in dados.items():
                    if normalizar_cnpj(cnpj) != cadastro["cnpj"]:
                        continue
                    periodo = _data(referencia)
                    if not periodo:
                        continue
                    for metrica in ("patrimonio_liquido", "ativo_total", "disponibilidades_caixa", "rendimento_por_cota", "cotas_emitidas", "cotistas"):
                        valor = _float_cvm(metricas.get(metrica))
                        if valor is None:
                            continue
                        fundamentos.append({
                            "identificador": _id(ticker, "FII_MENSAL", periodo, metrica, "CVM"),
                            "ticker": ticker, "cnpj": cadastro["cnpj"], "classe": "FII",
                            "periodo_inicio": None, "periodo_fim": periodo, "exercicio": periodo.year,
                            "periodicidade": "MENSAL", "documento": "INFORME_MENSAL",
                            "escopo": "FUNDO", "demonstracao": "INFORME_MENSAL", "conta_codigo": None,
                            "metrica": metrica, "valor": valor,
                            "unidade": "BRL_COTA" if metrica == "rendimento_por_cota" else ("QUANTIDADE" if metrica in {"cotas_emitidas", "cotistas"} else "BRL"),
                            "moeda": "BRL", "fonte": "CVM_DADOS_ABERTOS", "qualidade_fonte": "OFICIAL",
                            "url_origem": URL_CVM["FII_MENSAL"].format(ano=ano),
                        })
            except Exception as exc:
                falhas.append({"fonte": "FII_MENSAL", "ano": ano, "erro": type(exc).__name__})

    if not fundamentos:
        falhas.append({"fonte": "CVM", "ano": None, "erro": "SEM_DEMONSTRACOES_PARA_CNPJ"})

    proventos, eventos = [], []
    try:
        if ticker_factory is None:
            import yfinance as yf
            ticker_factory = yf.Ticker
        from services.proventos_eventos import extrair_eventos_yahoo
        proventos, eventos = extrair_eventos_yahoo(
            ticker, cadastro["classe"], ticker_factory(f"{ticker}.SA"),
            date(hoje.year - anos, 1, 1), hoje,
        )
    except Exception as exc:
        falhas.append({"fonte": "YAHOO_EVENTOS", "ano": None, "erro": type(exc).__name__})

    nivel_vpa = _elegibilidade_vpa(session_factory, cadastro)
    indicadores = derivar_indicadores(
        ticker, cadastro["classe"], fundamentos,
        proventos=proventos, eventos=eventos, permitir_vpa=nivel_vpa or False,
    )
    setor = cadastro.get("setor")
    if cadastro["classe"] == "ACAO" and not setor:
        try:
            from services.planilhas import buscar_ativo_na_planilha
            dados_planilha = buscar_ativo_na_planilha(ticker, False) or {}
            setor = dados_planilha.get("setor") or dados_planilha.get("subsetor")
        except Exception:
            setor = None
    coberturas = avaliar_cobertura(ticker, cadastro["classe"], fundamentos, indicadores, setor=setor)

    # O Neon é a base central: um problema no espelho do Sheets não pode
    # descartar fundamentos já coletados da CVM.
    sessao = session_factory()
    try:
        _persistir(sessao, fundamentos, indicadores, coberturas,
                   limpar_vpa_tickers=() if nivel_vpa else (ticker,))
        from services.fundamentos_consolidados import podar_trimestres
        podar_trimestres(sessao, fundamentos, hoje.year)
        from services.proventos_eventos import _persistir as persistir_eventos
        persistir_eventos(sessao, proventos, eventos)
        sessao.commit()
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()

    planilha_resultado = {"estado": "AGENDADO_NO_LOTE", "fundamentos": 0, "indicadores": 0, "coberturas": 0}
    espelho_lote = None
    if espelhar_planilha:
        try:
            from services.planilha_fundamentos_valuation import gravar_fundamentos_planilha
            from services.planilha_eventos_mercado import gravar_eventos_planilha
            planilha_resultado = gravar_fundamentos_planilha(
                fundamentos, indicadores, coberturas, planilha=planilha
            )
            gravar_eventos_planilha(proventos, eventos, planilha=planilha)
            planilha_resultado["estado"] = "OK"
        except Exception as exc:
            detalhe = {"fonte": "GOOGLE_SHEETS_ESPELHO", "erro": type(exc).__name__}
            falhas.append(detalhe)
            planilha_resultado.update({"estado": "PENDENTE", "erro": type(exc).__name__})
            print(f"Espelho do Sheets pendente para {ticker}; dados confirmados no Neon ({type(exc).__name__}).")
    else:
        # A fila reúne os registros de até dez ações e faz uma única leitura e
        # uma única gravação por aba. Isso evita o limite de leitura do Sheets.
        espelho_lote = {
            "fundamentos": fundamentos, "indicadores": indicadores,
            "coberturas": coberturas, "proventos": proventos, "eventos": eventos,
        }

    return {
        "status": "ok" if fundamentos else "falha",
        "ticker": ticker, "classe": cadastro["classe"], "anos_solicitados": anos,
        "fundamentos": len(fundamentos), "indicadores": len(indicadores),
        "periodos_anuais": len({f["exercicio"] for f in fundamentos if f["periodicidade"] == "ANUAL"}),
        "periodos_trimestrais": len({f["periodo_fim"] for f in fundamentos if f["periodicidade"] == "TRIMESTRAL"}),
        "metodos_total": sum(1 for item in coberturas if item["status"] != "NAO_APLICAVEL"),
        "proventos": len(proventos), "eventos": len(eventos),
        "metodos_prontos": sum(1 for item in coberturas if item["status"] in {"PRONTO", "PREMISSAS_NECESSARIAS"}),
        "falhas": falhas, "planilha": planilha_resultado,
        "ordem_persistencia": "FONTE_NEON_ESPELHO_SHEETS",
        **({"espelho_lote": espelho_lote} if espelho_lote is not None else {}),
    }


"""Auditoria deterministica de campos financeiros ausentes.

Este modulo nao preenche valores por inferencia. Ele identifica o que existe,
o que falta e qual evidencia sustenta cada campo. A IA pode receber os PDFs e
gerar uma sugestao, mas a sugestao permanece pendente ate haver evidencia
localizavel no documento ou confirmacao humana.
"""
from __future__ import annotations

from datetime import datetime
import json


CAMPOS_OBRIGATORIOS = {
    "ACAO": (
        "nome_emissor", "setor", "subsetor", "cnpj", "preco", "receita",
        "lucro_liquido", "divida_liquida", "fluxo_caixa_operacional",
        "acoes_em_circulacao", "data_referencia",
    ),
    "FII": (
        "nome_fundo", "segmentos", "tipo_fundo", "pvp", "dy",
        "vacancia", "inadimplencia", "numero_imoveis", "patrimonio_liquido",
        "concentracao_locatarios", "data_referencia",
    ),
    "ETF": (
        "nome_fundo", "indice_referencia", "gestora", "taxa_administracao",
        "liquidez", "patrimonio_liquido", "tracking_difference",
        "data_referencia",
    ),
    "BDR": (
        "nome_emissor", "empresa_subjacente", "mercado_origem", "moeda",
        "proporcao_certificado", "liquidez", "data_referencia",
    ),
}


def _preenchido(valor):
    if valor is None:
        return False
    if isinstance(valor, str):
        return bool(valor.strip())
    return True


def avaliar_completude(classe, dados, evidencias=None):
    """Retorna a cobertura de um ativo sem mascarar campos ausentes.

    ``evidencias`` deve ser um mapa campo -> lista de evidencias. Para campos
    sensiveis de FII (numero_imoveis, segmentos, vacancia e inadimplencia), um
    valor sem evidencia documental e classificado como ``REVISAR``.
    """
    classe = str(classe or "").upper().strip()
    if classe not in CAMPOS_OBRIGATORIOS:
        raise ValueError(f"classe de ativo desconhecida: {classe}")
    dados = dados or {}
    evidencias = evidencias or {}
    obrigatorios = list(CAMPOS_OBRIGATORIOS[classe])
    preenchidos = [campo for campo in obrigatorios if _preenchido(dados.get(campo))]
    pendentes = [campo for campo in obrigatorios if campo not in preenchidos]
    evidencias_normalizadas = []
    for campo, itens in evidencias.items():
        if isinstance(itens, str):
            itens = [itens]
        for item in itens or []:
            if item:
                evidencias_normalizadas.append({"campo": campo, "referencia": str(item)})

    sensiveis_fii = {"numero_imoveis", "segmentos", "vacancia", "inadimplencia"}
    sem_evidencia_sensivel = []
    if classe == "FII":
        sem_evidencia_sensivel = [
            campo for campo in sensiveis_fii
            if campo in preenchidos and not evidencias.get(campo)
        ]
        pendentes = sorted(set(pendentes + sem_evidencia_sensivel))

    if not preenchidos:
        status = "SEM_DADOS"
    elif pendentes:
        status = "REVISAR" if sem_evidencia_sensivel else "PARCIAL"
    else:
        status = "COMPLETO"
    return {
        "classe": classe,
        "status": status,
        "campos_obrigatorios": obrigatorios,
        "campos_preenchidos": sorted(preenchidos),
        "campos_pendentes": pendentes,
        "evidencias": evidencias_normalizadas,
        "cobertura": round(len(preenchidos) / len(obrigatorios) * 100, 2),
        "atualizado_em": datetime.utcnow().isoformat(),
    }


def registrar_auditoria(sessao, ticker, classe, dados, evidencias=None,
                        observacoes=None, ia_status="NAO_SOLICITADA"):
    """Persiste um resultado em Neon; a migracao 0027 deve estar aplicada."""
    from sqlalchemy import text

    relatorio = avaliar_completude(classe, dados, evidencias)
    sessao.execute(text("""
        INSERT INTO auditorias_completude_ativos
          (ticker, classe, status, campos_obrigatorios, campos_preenchidos,
           campos_pendentes, evidencias, observacoes, revisao_ia_status,
           atualizado_em)
        VALUES (:ticker, :classe, :status, CAST(:obrigatorios AS jsonb),
          CAST(:preenchidos AS jsonb), CAST(:pendentes AS jsonb),
          CAST(:evidencias AS jsonb), :observacoes, :ia_status, NOW())
    """), {
        "ticker": str(ticker or "").upper().strip(),
        "classe": relatorio["classe"],
        "status": relatorio["status"],
        "obrigatorios": json.dumps(relatorio["campos_obrigatorios"]),
        "preenchidos": json.dumps(relatorio["campos_preenchidos"]),
        "pendentes": json.dumps(relatorio["campos_pendentes"]),
        "evidencias": json.dumps(relatorio["evidencias"]),
        "observacoes": observacoes,
        "ia_status": ia_status,
    })
    sessao.commit()
    return relatorio

"""Auditoria deterministica de campos financeiros ausentes.

Este modulo nao preenche valores por inferencia. Ele identifica o que existe,
o que falta e qual evidencia sustenta cada campo. A IA pode receber os PDFs e
gerar uma sugestao, mas a sugestao permanece pendente ate haver evidencia
localizavel no documento ou confirmacao humana.

FII: a cobertura e medida por tipo de fundo (Papel/Tijolo/Hibrido/FOF),
unindo o que ja existe no Neon (indicadores de mercado de ``snapshots_fiis``,
patrimonio de ``dados_financeiros_fiis``, classificacao aplicada de
``evidencias_taxonomia_ativos``, nome do catalogo) com as evidencias da
extracao gerencial (``documentos_qualitativos.resumo_ia``). Antes a auditoria
recebia so 5 campos da extracao gerencial de um unico documento e cobrava
11 campos de todo fundo: ``COMPLETO`` era inalcancavel por construcao
(0/31 em 2026-12-14, 29 REVISAR e 2 PARCIAL).

Regra do fundo de papel (por campo, nunca o fundo inteiro): WALT, inquilinos,
vacancia, numero de imoveis e concentracao de locatarios nao se aplicam
(``N/A``: fora do denominador, sem cobranca e sem chamada de IA); a
alavancagem se aplica a papel e continua cobrada/extraida. FOF segue a mesma
logica nos campos imobiliarios diretos (a carteira e de cotas de FIIs) e
tambem nao cobra inadimplencia. Hibrido cobra tudo. Tipo desconhecido cobra
tudo (fail-open: nunca pular campo por falta de classificacao) e o proprio
``tipo_fundo`` fica pendente.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import unicodedata


CAMPOS_OBRIGATORIOS = {
    "ACAO": (
        "nome_emissor", "setor", "subsetor", "cnpj", "preco", "receita",
        "lucro_liquido", "divida_liquida", "fluxo_caixa_operacional",
        "acoes_em_circulacao", "data_referencia",
    ),
    # FII: lista completa (tijolo/hibrido/desconhecido). Papel e FOF usam
    # subconjuntos via CAMPOS_FII_POR_TIPO; ver campos_obrigatorios_fii().
    "FII": (
        "nome_fundo", "tipo_fundo", "segmentos", "pvp", "dy", "liquidez",
        "patrimonio_liquido", "alavancagem", "inadimplencia", "vacancia",
        "numero_imoveis", "concentracao_locatarios", "walt", "inquilinos",
        "data_referencia",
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

# Campos que todo FII tem, qualquer que seja o tipo. Alavancagem esta aqui:
# ela existe em fundo de papel e nao pode ser pulada junto com o resto.
CAMPOS_FII_BASE = (
    "nome_fundo", "tipo_fundo", "segmentos", "pvp", "dy", "liquidez",
    "patrimonio_liquido", "alavancagem", "data_referencia",
)
# Campos de imovel/locatario direto: nao existem em fundo de papel nem em
# FOF. Sao os N/A da regra por campo (null + "N/A — fundo de papel" na
# extracao; aqui, fora do denominador da cobertura).
CAMPOS_FII_IMOBILIARIOS = (
    "vacancia", "numero_imoveis", "concentracao_locatarios", "walt",
    "inquilinos",
)
# Inadimplencia existe em papel (devedores de CRI) e em tijolo/hibrido;
# em FOF nao ha devedor direto cobravel no gerencial do proprio fundo.
CAMPOS_FII_POR_TIPO = {
    "Papel": CAMPOS_FII_BASE + ("inadimplencia",),
    "FOF": CAMPOS_FII_BASE,
    "Tijolo": CAMPOS_FII_BASE + ("inadimplencia",) + CAMPOS_FII_IMOBILIARIOS,
    "Híbrido": CAMPOS_FII_BASE + ("inadimplencia",) + CAMPOS_FII_IMOBILIARIOS,
}

AVISO_PAPEL = "N/A — fundo de papel"
AVISO_FOF = "N/A — fundo de fundos"

# Valor presente mas sem referencia localizavel (trecho do gerencial ou
# fonte+data da tabela de origem) nao conta como completo nestes campos.
CAMPOS_SENSIVEIS_FII = frozenset(
    CAMPOS_FII_IMOBILIARIOS
    + ("segmentos", "inadimplencia", "alavancagem")
)

# Nomes que a extracao gerencial/IA usa para o mesmo campo auditado. Sem
# este mapa a evidencia chegava com outra chave (ex.: "vacancia_fisica_pct")
# e o campo era cobrado como sem prova mesmo com trecho literal.
ALIASES_CAMPOS_FII = {
    "segmento": "segmentos",
    "vacancia_fisica": "vacancia",
    "vacancia_financeira": "vacancia",
    "vacancia_fisica_pct": "vacancia",
    "vacancia_financeira_pct": "vacancia",
    "qtd_imoveis": "numero_imoveis",
    "quantidade_imoveis": "numero_imoveis",
    "imoveis": "numero_imoveis",
    "concentracao": "concentracao_locatarios",
    "concentracao_inquilinos": "concentracao_locatarios",
    "walt_anos": "walt",
    "alavancagem_pct": "alavancagem",
    "patrimonio": "patrimonio_liquido",
    "pl": "patrimonio_liquido",
    "tipo": "tipo_fundo",
    "nome": "nome_fundo",
}


def _sem_acento(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in texto if not unicodedata.combining(c))


def normalizar_tipo_fundo(tipo):
    """Macro canonica (Papel/Tijolo/Hibrido/FOF) ou None se nao identifica.

    Aceita a classe da taxonomia ("Papel", "Híbrido") e rotulos de mandato
    ("papel/cri", "fundo de papel", "cotas de fiis"). Segmento de atuacao
    ("Logística", "CRI" isolado em lista mista) nao prova tipo: lista so e
    papel quando TODOS os itens sao de papel, igual a trava da extracao.
    """
    if isinstance(tipo, (list, tuple, set)):
        normalizados = [normalizar_tipo_fundo(item) for item in tipo]
        if normalizados and all(item == "Papel" for item in normalizados):
            return "Papel"
        return None
    chave = " ".join(_sem_acento(tipo).lower().replace("/", " ").split())
    if not chave:
        return None
    if chave in ("papel", "papel cri", "cri", "fundo de papel",
                 "titulos e valores mobiliarios", "recebiveis"):
        return "Papel"
    if chave in ("tijolo", "fundo de tijolo"):
        return "Tijolo"
    if chave in ("hibrido", "misto", "multiestrategia", "multi estrategia"):
        return "Híbrido"
    if chave in ("fof", "fundo de fundos", "cotas de fiis",
                 "cotas de fundos", "fundo de cotas"):
        return "FOF"
    return None


def campos_obrigatorios_fii(tipo_fundo):
    """(aplicaveis, nao_aplicaveis) para o tipo; desconhecido cobra tudo."""
    tipo = normalizar_tipo_fundo(tipo_fundo)
    aplicaveis = list(CAMPOS_FII_POR_TIPO.get(tipo, CAMPOS_OBRIGATORIOS["FII"]))
    nao_aplicaveis = [
        campo for campo in CAMPOS_OBRIGATORIOS["FII"]
        if campo not in aplicaveis
    ]
    return aplicaveis, nao_aplicaveis


def _preenchido(valor):
    if valor is None:
        return False
    if isinstance(valor, str):
        texto = valor.strip()
        # Marcador de nao-aplicavel nao e dado: "N/A — fundo de papel"
        # gravado como texto nao pode contar como campo preenchido.
        return bool(texto) and not texto.upper().startswith("N/A")
    if isinstance(valor, (list, tuple, set, dict)):
        return bool(valor)
    return True


def _normalizar_evidencias(evidencias):
    """Mapa campo canonico -> [referencias], aceitando aliases da IA."""
    normalizadas = {}
    for campo, itens in (evidencias or {}).items():
        campo = str(campo or "").strip()
        campo = ALIASES_CAMPOS_FII.get(campo, campo)
        if isinstance(itens, str):
            itens = [itens]
        for item in itens or []:
            if item and str(item).strip():
                normalizadas.setdefault(campo, []).append(str(item))
    return normalizadas


def avaliar_completude(classe, dados, evidencias=None, tipo_fundo=None):
    """Retorna a cobertura de um ativo sem mascarar campos ausentes.

    ``evidencias`` deve ser um mapa campo -> lista de referencias
    localizaveis (trecho literal do gerencial ou fonte+data da tabela de
    origem). Para FII a lista de campos depende do tipo (``tipo_fundo`` ou
    ``dados["tipo_fundo"]``): campos nao aplicaveis ao tipo saem do
    denominador e sao listados em ``campos_nao_aplicaveis`` com o motivo,
    nunca como pendencia. Campo sensivel preenchido sem evidencia fica em
    ``campos_sem_evidencia``, continua pendente e nao entra na cobertura.
    """
    classe = str(classe or "").upper().strip()
    if classe not in CAMPOS_OBRIGATORIOS:
        raise ValueError(f"classe de ativo desconhecida: {classe}")
    dados = dict(dados or {})
    # Aliases tambem nos dados: quem monta o dict nao precisa traduzir
    # vacancia_fisica_pct/qtd_imoveis/alavancagem_pct na mao.
    for alias, canonico in ALIASES_CAMPOS_FII.items():
        if canonico not in dados and alias in dados:
            dados[canonico] = dados[alias]
    evidencias = _normalizar_evidencias(evidencias)

    tipo = None
    nao_aplicaveis = []
    if classe == "FII":
        tipo = normalizar_tipo_fundo(
            tipo_fundo if tipo_fundo is not None else dados.get("tipo_fundo")
        )
        if tipo and not _preenchido(dados.get("tipo_fundo")):
            dados["tipo_fundo"] = tipo
        obrigatorios, nao_aplicaveis = campos_obrigatorios_fii(tipo)
    else:
        obrigatorios = list(CAMPOS_OBRIGATORIOS[classe])

    preenchidos = [campo for campo in obrigatorios if _preenchido(dados.get(campo))]
    pendentes = [campo for campo in obrigatorios if campo not in preenchidos]

    sem_evidencia = []
    if classe == "FII":
        sem_evidencia = [
            campo for campo in preenchidos
            if campo in CAMPOS_SENSIVEIS_FII and not evidencias.get(campo)
        ]
        pendentes = sorted(set(pendentes + sem_evidencia))

    evidencias_normalizadas = [
        {"campo": campo, "referencia": referencia}
        for campo, referencias in evidencias.items()
        for referencia in referencias
    ]
    aviso_na = AVISO_PAPEL if tipo == "Papel" else AVISO_FOF if tipo == "FOF" else None
    confirmados = [campo for campo in preenchidos if campo not in sem_evidencia]
    if not preenchidos:
        status = "SEM_DADOS"
    elif pendentes:
        status = "REVISAR" if sem_evidencia else "PARCIAL"
    else:
        status = "COMPLETO"
    return {
        "classe": classe,
        "tipo_fundo": tipo,
        "status": status,
        "campos_obrigatorios": obrigatorios,
        "campos_preenchidos": sorted(preenchidos),
        "campos_pendentes": pendentes,
        "campos_sem_evidencia": sorted(sem_evidencia),
        "campos_nao_aplicaveis": [
            {"campo": campo, "motivo": aviso_na} for campo in nao_aplicaveis
        ],
        "evidencias": evidencias_normalizadas,
        "cobertura": round(len(confirmados) / len(obrigatorios) * 100, 2)
        if obrigatorios else 0.0,
        "atualizado_em": datetime.now(timezone.utc).isoformat(),
    }


def registrar_auditoria(sessao, ticker, classe, dados, evidencias=None,
                        observacoes=None, ia_status="NAO_SOLICITADA",
                        tipo_fundo=None):
    """Persiste um resultado em Neon; a migracao 0027 deve estar aplicada."""
    from sqlalchemy import text

    relatorio = avaliar_completude(classe, dados, evidencias, tipo_fundo=tipo_fundo)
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


# ---------------------------------------------------------------------------
# Uniao Neon + extracao gerencial (FII)
# ---------------------------------------------------------------------------

def _referencia(tabela, data_referencia, fonte=None):
    partes = [tabela]
    if data_referencia:
        partes.append(str(data_referencia)[:10])
    if fonte:
        partes.append(f"fonte {fonte}")
    return " ".join(partes)


def _evidencias_da_extracao(extracao, documento):
    """{campo: [trecho]} das evidencias literais de uma extracao gerencial."""
    resultado = {}
    for item in (extracao or {}).get("evidencias") or []:
        if not isinstance(item, dict):
            continue
        campo = str(item.get("campo") or "").strip()
        trecho = str(item.get("trecho") or "").strip()
        if campo and trecho:
            resultado.setdefault(campo, []).append(
                f"{documento}: {trecho}" if documento else trecho
            )
    return resultado


def montar_dados_fii(fontes):
    """Une as fontes ja lidas de um FII em (dados, evidencias, meta).

    ``fontes`` e um dict de linhas (dict ou None) com as chaves:
    ``catalogo`` (nome_emissor/setor), ``taxonomia`` (classe/segmento/fonte
    da evidencia aplicada mais recente), ``conflitos_tipo`` (classes
    aplicadas distintas), ``snapshot`` (ultimo snapshots_fiis),
    ``financeiro`` (ultimo dados_financeiros_fiis), ``extracao_gerencial``
    (resumo_ia.extracao_gerencial) e ``extracao_estruturada``
    (resumo_ia.extracao_gerencial_dados.extracao), mais ``documento``
    (rotulo do gerencial, ex.: "gerencial 2026-11 id_b3 123").

    Nada e inventado: campo sem valor em nenhuma fonte fica ausente e vira
    pendencia; valor de IA sem trecho e sem corroboracao de outra fonte
    fica sem evidencia e vira REVISAR. A concentracao de locatarios e o
    maior pct_receita dos inquilinos extraidos (calculo sobre dado
    extraido, com a mesma evidencia), nunca uma estimativa.
    """
    fontes = fontes or {}
    catalogo = fontes.get("catalogo") or {}
    taxonomia = fontes.get("taxonomia") or {}
    snapshot = fontes.get("snapshot") or {}
    financeiro = fontes.get("financeiro") or {}
    gerencial = fontes.get("extracao_gerencial") or {}
    estruturada = fontes.get("extracao_estruturada") or {}
    documento = fontes.get("documento") or "relatorio gerencial"

    dados = {}
    evidencias = {}

    def definir(campo, valor, referencia=None):
        if campo not in dados and _preenchido(valor):
            dados[campo] = valor
            if referencia:
                evidencias.setdefault(campo, []).append(referencia)

    # Nome: catalogo (write-once). Ticker sozinho nao e nome do fundo.
    definir("nome_fundo", catalogo.get("nome_emissor") or catalogo.get("nome"),
            "ativos_catalogo/catalogo_acoes_fiis")

    # Tipo/segmento: evidencia de taxonomia aplicada (mais recente, mesma
    # precedencia de services/taxonomia_fiis_automatica). Sem taxonomia, o
    # fundo_papel da extracao estruturada identifica papel; segmento da IA
    # sozinho nao classifica (segmento de atuacao nao e mandato).
    tipo = normalizar_tipo_fundo(taxonomia.get("classe"))
    if tipo:
        definir("tipo_fundo", tipo,
                _referencia("evidencias_taxonomia_ativos", None,
                            taxonomia.get("fonte")))
    elif estruturada.get("fundo_papel"):
        definir("tipo_fundo", "Papel", f"{documento}: fundo_papel=true")
        tipo = "Papel"
    definir("segmentos", taxonomia.get("segmento"),
            _referencia("evidencias_taxonomia_ativos", None,
                        taxonomia.get("fonte")))
    if "segmentos" not in dados:
        definir("segmentos", gerencial.get("segmentos"))

    # Mercado (Neon): P/VP, DY e liquidez ja coletados todo dia; a
    # auditoria antiga nao os lia e cobrava como se nao existissem.
    ref_snapshot = _referencia("snapshots_fiis",
                               snapshot.get("data_referencia"),
                               snapshot.get("fonte"))
    for campo in ("pvp", "dy", "liquidez"):
        definir(campo, snapshot.get(campo), ref_snapshot)
    definir("patrimonio_liquido", financeiro.get("patrimonio_liquido"),
            _referencia("dados_financeiros_fiis",
                        financeiro.get("data_referencia"),
                        financeiro.get("fonte")))

    # Gerencial (IA com trecho): vacancia/inadimplencia/numero de imoveis
    # do resumo e WALT/alavancagem/inquilinos da extracao estruturada.
    evidencias_gerencial = _evidencias_da_extracao(gerencial, documento)
    evidencias_estruturada = _evidencias_da_extracao(estruturada, documento)
    for campo in ("vacancia", "inadimplencia", "numero_imoveis"):
        definir(campo, gerencial.get(campo))
    definir("vacancia", estruturada.get("vacancia_fisica_pct"))
    definir("vacancia", estruturada.get("vacancia_financeira_pct"))
    definir("vacancia", financeiro.get("vacancia_fisica"),
            _referencia("dados_financeiros_fiis",
                        financeiro.get("data_referencia"),
                        financeiro.get("fonte")))
    definir("walt", estruturada.get("walt_anos"))
    definir("alavancagem", estruturada.get("alavancagem_pct"))
    inquilinos = estruturada.get("inquilinos") or []
    definir("inquilinos", inquilinos)
    pcts = [
        item.get("pct_receita") for item in inquilinos
        if isinstance(item, dict) and isinstance(item.get("pct_receita"),
                                                 (int, float))
    ]
    if pcts:
        definir("concentracao_locatarios", max(pcts))
        evidencias.setdefault("concentracao_locatarios", []).extend(
            evidencias_estruturada.get("inquilinos", [])
        )

    # Corroboracao do Neon para campos que a extracao nao trouxe (ou trouxe
    # sem trecho): qtd_imoveis/WALT/alavancagem do snapshot carregam o
    # ultimo valor conhecido com fonte+data. qtd_imoveis=0 em papel nao e
    # dado (campo N/A) e em tijolo nao prova quantidade: so entra se > 0.
    if "numero_imoveis" not in dados:
        qtd = snapshot.get("qtd_imoveis")
        if isinstance(qtd, (int, float)) and qtd > 0:
            definir("numero_imoveis", qtd, ref_snapshot)
    elif not evidencias_gerencial.get("numero_imoveis"):
        qtd = snapshot.get("qtd_imoveis")
        if isinstance(qtd, (int, float)) and qtd > 0:
            evidencias.setdefault("numero_imoveis", []).append(ref_snapshot)
    definir("walt", snapshot.get("walt"), ref_snapshot)
    definir("alavancagem", snapshot.get("alavancagem"), ref_snapshot)

    for mapa in (evidencias_gerencial, evidencias_estruturada):
        for campo, referencias in mapa.items():
            evidencias.setdefault(campo, []).extend(referencias)

    # Data de referencia: a evidencia mais recente usada na uniao.
    datas = [
        str(valor)[:10] for valor in (
            snapshot.get("data_referencia"),
            financeiro.get("data_referencia"),
            estruturada.get("data_referencia"),
        ) if valor
    ]
    if datas:
        definir("data_referencia", max(datas))

    meta = {
        "tipo_fundo": tipo,
        "conflitos_tipo": sorted(set(fontes.get("conflitos_tipo") or [])),
        "documento": documento if (gerencial or estruturada) else None,
    }
    return dados, evidencias, meta


def _linha(sessao, sql, ticker):
    from sqlalchemy import text

    linha = sessao.execute(text(sql), {"ticker": ticker}).mappings().first()
    return dict(linha) if linha else None


def coletar_fontes_fii_neon(sessao, ticker, extracao_gerencial=None,
                            extracao_estruturada=None, documento=None):
    """Le (somente leitura) as fontes do FII no Neon para montar_dados_fii.

    Extracoes recem-geradas no fluxo de documentos podem ser passadas e
    vencem as gravadas no ultimo gerencial; sem elas, usa o resumo_ia do
    gerencial mais recente. Nenhuma chamada de IA e feita aqui.
    """
    ticker = str(ticker or "").strip().upper()
    catalogo = _linha(sessao, """
        SELECT c.nome_emissor, c.setor FROM ativos_catalogo c
         WHERE upper(c.ticker) = :ticker
        UNION ALL
        SELECT c.nome, c.setor FROM catalogo_acoes_fiis c
         WHERE upper(c.ticker) = :ticker AND c.classe = 'FII'
        UNION ALL
        SELECT c.nome_oficial, NULL FROM cadastro_cnpj_fiis c
         WHERE upper(c.ticker) = :ticker
        LIMIT 1
    """, ticker)
    taxonomia = _linha(sessao, """
        SELECT e.classe, e.segmento, e.fonte
          FROM evidencias_taxonomia_ativos e
          JOIN ativos a ON a.id = e.ativo_id
         WHERE upper(a.ticker) = :ticker AND e.aplicado IS TRUE
           AND e.classe IS NOT NULL
         ORDER BY e.criado_em DESC, e.id DESC
         LIMIT 1
    """, ticker)
    from sqlalchemy import text

    conflitos = [
        linha[0] for linha in sessao.execute(text("""
            SELECT DISTINCT e.classe
              FROM evidencias_taxonomia_ativos e
              JOIN ativos a ON a.id = e.ativo_id
             WHERE upper(a.ticker) = :ticker AND e.aplicado IS TRUE
               AND e.classe IS NOT NULL
        """), {"ticker": ticker}).all()
    ]
    snapshot = _linha(sessao, """
        SELECT s.data_referencia, s.fonte, s.pvp, s.dy, s.liquidez,
               s.qtd_imoveis, s.walt, s.alavancagem
          FROM snapshots_fiis s JOIN ativos a ON a.id = s.ativo_id
         WHERE upper(a.ticker) = :ticker
         ORDER BY s.data_referencia DESC, s.id DESC
         LIMIT 1
    """, ticker)
    financeiro = _linha(sessao, """
        SELECT d.data_referencia, d.fonte, d.patrimonio_liquido,
               d.vacancia_fisica, d.vacancia_financeira
          FROM dados_financeiros_fiis d JOIN ativos a ON a.id = d.ativo_id
         WHERE upper(a.ticker) = :ticker
         ORDER BY d.data_referencia DESC, d.id DESC
         LIMIT 1
    """, ticker)
    gerencial = extracao_gerencial
    estruturada = extracao_estruturada
    rotulo = documento
    if gerencial is None or estruturada is None:
        doc = _linha(sessao, """
            SELECT d.resumo_ia, d.id_b3, d.assunto, d.data_publicacao
              FROM documentos_qualitativos d
              JOIN ativos a ON a.id = d.ativo_id
             WHERE upper(a.ticker) = :ticker AND d.resumo_ia IS NOT NULL
               AND d.tipo_documento ILIKE '%gerencial%'
             ORDER BY d.data_publicacao DESC NULLS LAST, d.id DESC
             LIMIT 1
        """, ticker)
        if doc:
            try:
                resumo = json.loads(doc["resumo_ia"]) \
                    if isinstance(doc["resumo_ia"], str) else doc["resumo_ia"]
            except (TypeError, ValueError):
                resumo = {}
            resumo = resumo or {}
            if gerencial is None:
                gerencial = resumo.get("extracao_gerencial")
            if estruturada is None:
                estruturada = (
                    resumo.get("extracao_gerencial_dados") or {}
                ).get("extracao")
            rotulo = rotulo or (
                f"gerencial {doc.get('assunto') or ''} "
                f"id_b3 {doc.get('id_b3') or ''}").strip()
    return {
        "catalogo": catalogo,
        "taxonomia": taxonomia,
        "conflitos_tipo": conflitos,
        "snapshot": snapshot,
        "financeiro": financeiro,
        "extracao_gerencial": gerencial,
        "extracao_estruturada": estruturada,
        "documento": rotulo,
    }


def auditar_fii(sessao, ticker, extracao_gerencial=None,
                extracao_estruturada=None, documento=None, registrar=False,
                ia_status="NAO_SOLICITADA"):
    """Audita um FII unindo Neon + gerencial; grava so se registrar=True."""
    fontes = coletar_fontes_fii_neon(
        sessao, ticker, extracao_gerencial=extracao_gerencial,
        extracao_estruturada=extracao_estruturada, documento=documento,
    )
    dados, evidencias, meta = montar_dados_fii(fontes)
    observacoes = (
        "Uniao Neon (snapshots_fiis/dados_financeiros_fiis/taxonomia/"
        "catalogo) + extracao gerencial; cobertura por tipo de fundo, "
        "campos N/A fora do denominador."
    )
    if len(meta["conflitos_tipo"]) > 1:
        observacoes += (
            " Classificacoes aplicadas conflitantes: "
            + ", ".join(meta["conflitos_tipo"])
            + f"; usada a mais recente ({meta['tipo_fundo']})."
        )
    if registrar:
        relatorio = registrar_auditoria(
            sessao, ticker, "FII", dados, evidencias,
            observacoes=observacoes, ia_status=ia_status,
            tipo_fundo=meta["tipo_fundo"],
        )
    else:
        relatorio = avaliar_completude(
            "FII", dados, evidencias, tipo_fundo=meta["tipo_fundo"])
    relatorio["ticker"] = str(ticker or "").strip().upper()
    relatorio["meta"] = meta
    return relatorio


def auditar_fiis(sessao, tickers=None, registrar=False):
    """Audita todos os FIIs de ``ativos`` (ou os tickers dados), sem IA."""
    if tickers is None:
        from sqlalchemy import text

        tickers = [
            linha[0] for linha in sessao.execute(text(
                "SELECT ticker FROM ativos WHERE tipo = 'FII' ORDER BY ticker"
            )).all()
        ]
    return [
        auditar_fii(sessao, ticker, registrar=registrar)
        for ticker in tickers
    ]

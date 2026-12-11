"""Leitura e gravação das configurações operacionais persistidas no Neon.

Item 40 da auditoria de 08/12/2026: os painéis globais "Janela de
documentos" e "Filtro de coleta" da Central foram removidos como
duplicados do painel "Tipos e janela por classe" (PR #168), que é a
fonte única da coleta documental. As chaves globais
(``janela_documentos_dias``/``tipos_documentos_coleta``) e os endpoints
``document-window``/``document-types`` continuam existindo por
compatibilidade, mas como espelho/legado: escrever neles reflete nas
regras por classe e salvar regras atualiza o espelho. Nenhuma coleta
pode depender de um valor global escondido, sem tela para mudá-lo.
"""

from datetime import date, datetime
import json
import unicodedata

from pipeline_dados.banco_dados import ConfiguracaoSistema

CHAVE_JANELA_DOCUMENTOS = "janela_documentos_dias"
CHAVE_TIPOS_DOCUMENTOS = "tipos_documentos_coleta"
CHAVE_REGRAS_DOCUMENTOS = "regras_documentos_coleta"
JANELA_DOCUMENTOS_PADRAO = 30
JANELA_DOCUMENTOS_MINIMA = 1
JANELA_DOCUMENTOS_MAXIMA = 365
# O acervo documental foi reiniciado em dezembro de 2026.
DATA_MINIMA_DOCUMENTAL = date(2026, 12, 1)

TIPOS_DOCUMENTOS_PADRAO = {
    "FII": ["Relatorio Gerencial", "Fato Relevante", "Informe Mensal", "Aviso aos Cotistas", "Demonstracoes Financeiras", "Rendimentos", "Apresentação Trimestral De Resultados", "Informe Trimestral", "Edital de Convocacao", "Boletim de Voto a Distancia", "Comunicado ao Mercado", "Ata de Assembleia", "Assembleia Geral", "Nova Emissao de Cotas", "Oferta Publica", "Proposta Emissão de Cotas", "Laudo de Avaliacao", "Relatorio Anual", "Relatorio do Administrador", "Regulamento", "Prospecto", "Alteracao de Regulamento", "Relatório do Representante de Cotistas", "Carta Consulta", "Sumário das Decisões", "Proposta do Administrador", "Rentabilidade"],
    "ACAO": ["Fato Relevante", "Aviso aos Acionistas", "Comunicado ao Mercado", "Demonstracoes Financeiras", "Apresentação de Resultados", "Edital de Convocacao", "Boletim de Voto a Distancia"],
}

REGRAS_DOCUMENTOS_PADRAO = {
    classe: {"days": 30, "types": list(tipos)}
    for classe, tipos in TIPOS_DOCUMENTOS_PADRAO.items()
}

def _sem_acentos(valor):
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    return "".join(c for c in texto if not unicodedata.combining(c)).strip().casefold()

def _gravar_config(session, chave, valor, descricao):
    """Upsert de uma chave de configuração, sem commit (quem chama commita)."""
    item = session.get(ConfiguracaoSistema, chave)
    if item is None:
        item = ConfiguracaoSistema(chave=chave, valor=valor, descricao=descricao)
        session.add(item)
    else:
        item.valor = valor
        item.atualizado_em = datetime.now()
    return item


def _gravar_regras(session, normalizadas):
    """Grava as regras por classe e o espelho legado global, sem commit.

    O espelho (janela = maior janela entre as classes; tipos = tipos por
    classe) mantém os endpoints legados document-window/document-types
    coerentes com o painel, sem virar uma segunda configuração.
    """
    _gravar_config(
        session, CHAVE_REGRAS_DOCUMENTOS,
        json.dumps(normalizadas, ensure_ascii=False),
        "Janela e tipos documentais por classe de ativo.",
    )
    _gravar_config(
        session, CHAVE_TIPOS_DOCUMENTOS,
        json.dumps({k: list(v["types"]) for k, v in normalizadas.items()},
                   ensure_ascii=False),
        "Tipos de documentos aceitos na coleta oficial.",
    )
    return _gravar_config(
        session, CHAVE_JANELA_DOCUMENTOS,
        str(max(v["days"] for v in normalizadas.values())),
        "Janela máxima de coleta e processamento de documentos.",
    )


def obter_tipos_documentos(session=None):
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        # As regras por classe mandam; a chave global é só espelho/legado.
        item_regras = session.get(ConfiguracaoSistema, CHAVE_REGRAS_DOCUMENTOS)
        if item_regras is not None:
            dados = json.loads(item_regras.valor or "{}")
            return {
                k: [str(x).strip() for x in (dados.get(k) or {}).get("types", v)
                    if str(x).strip()]
                for k, v in TIPOS_DOCUMENTOS_PADRAO.items()
            }
        item = session.get(ConfiguracaoSistema, CHAVE_TIPOS_DOCUMENTOS)
        if item is None:
            return {k: list(v) for k, v in TIPOS_DOCUMENTOS_PADRAO.items()}
        dados = json.loads(item.valor or "{}")
        return {k: [str(x).strip() for x in dados.get(k, v) if str(x).strip()] for k, v in TIPOS_DOCUMENTOS_PADRAO.items()}
    except Exception:
        return {k: list(v) for k, v in TIPOS_DOCUMENTOS_PADRAO.items()}
    finally:
        if propria:
            session.close()

def definir_tipos_documentos(tipos, session=None):
    """Salva os tipos aceitos na coleta, sem apagar as classes nao informadas.

    Endpoint legado (item 40): o painel usa as regras por classe; esta
    escrita reflete nelas para nunca virar configuração escondida.

    Antes, uma classe ausente do payload era zerada (``.get(k, [])``), o que
    apagava silenciosamente os tipos da outra classe. Agora so as classes
    presentes no payload sao atualizadas; as demais mantem o valor salvo
    (ou o padrao, se ainda nao houver nada salvo).
    """
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        atuais = obter_tipos_documentos(session)
        entrada = tipos or {}
        permitidos = {}
        for k in TIPOS_DOCUMENTOS_PADRAO:
            if k in entrada:
                permitidos[k] = list(dict.fromkeys(str(x).strip() for x in entrada.get(k, []) if str(x).strip()))
            else:
                permitidos[k] = list(atuais.get(k, TIPOS_DOCUMENTOS_PADRAO[k]))
        # Legado (item 40): refletir nas regras por classe, preservando
        # os dias de cada classe — senão o endpoint seria uma tela
        # fingida, salvando um valor que a coleta não usa.
        regras = obter_regras_documentos(session)
        for k in TIPOS_DOCUMENTOS_PADRAO:
            if k in entrada:
                regras[k] = {"days": regras[k]["days"], "types": list(permitidos[k])}
        _gravar_regras(session, regras)
        session.commit()
        return permitidos
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()


def obter_regras_documentos(session=None):
    """Retorna janela e tipos separadamente para FII e ações."""
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_REGRAS_DOCUMENTOS)
        if item is None:
            tipos = obter_tipos_documentos(session)
            return {k: {"days": 30, "types": tipos[k]} for k in TIPOS_DOCUMENTOS_PADRAO}
        dados = json.loads(item.valor or "{}")
        regras = {}
        for classe, padrao in REGRAS_DOCUMENTOS_PADRAO.items():
            bruto = dados.get(classe, padrao)
            try:
                dias = normalizar_janela_documentos_dias(bruto.get("days", 30))
            except (AttributeError, ValueError):
                dias = 30
            tipos = bruto.get("types", padrao["types"]) if isinstance(bruto, dict) else padrao["types"]
            regras[classe] = {"days": dias, "types": [str(x).strip() for x in tipos if str(x).strip()]}
        return regras
    except Exception:
        return {k: {"days": 30, "types": list(v["types"])} for k, v in REGRAS_DOCUMENTOS_PADRAO.items()}
    finally:
        if propria:
            session.close()


def definir_regras_documentos(regras, session=None):
    """Salva as regras por classe, sem redefinir as classes nao informadas.

    Antes, uma classe ausente do payload voltava ao padrao (todos os tipos,
    30 dias), o que apagava silenciosamente a configuracao da outra classe.
    Agora so as classes presentes no payload sao atualizadas; as demais
    mantem a regra salva (ou o padrao, se ainda nao houver nada salvo).
    """
    entrada = regras or {}
    atuais = obter_regras_documentos(session)
    normalizadas = {}
    for classe, padrao in REGRAS_DOCUMENTOS_PADRAO.items():
        if classe in entrada:
            bruto = entrada.get(classe, {}) or {}
            dias = normalizar_janela_documentos_dias(bruto.get("days", padrao["days"]))
            tipos = list(dict.fromkeys(str(x).strip() for x in bruto.get("types", padrao["types"]) if str(x).strip()))
        else:
            base = atuais.get(classe, padrao)
            dias = normalizar_janela_documentos_dias(base.get("days", padrao["days"]))
            tipos = list(dict.fromkeys(str(x).strip() for x in base.get("types", padrao["types"]) if str(x).strip()))
        normalizadas[classe] = {"days": dias, "types": tipos}
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        _gravar_regras(session, normalizadas)
        session.commit()
        return normalizadas
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()

def tipo_documento_permitido(tipo, classe, session=None):
    alvo = _sem_acentos(tipo)
    regras = obter_regras_documentos(session).get(str(classe or "").upper(), {})
    return any(_sem_acentos(item) == alvo for item in regras.get("types", []))


def normalizar_janela_documentos_dias(valor):
    try:
        dias = int(valor)
    except (TypeError, ValueError) as exc:
        raise ValueError("A janela documental deve ser um número inteiro.") from exc
    if not JANELA_DOCUMENTOS_MINIMA <= dias <= JANELA_DOCUMENTOS_MAXIMA:
        raise ValueError(
            f"A janela documental deve ficar entre {JANELA_DOCUMENTOS_MINIMA} e "
            f"{JANELA_DOCUMENTOS_MAXIMA} dias."
        )
    return dias


def obter_janela_documentos_dias(session=None, classe=None):
    if classe:
        return obter_regras_documentos(session).get(str(classe).upper(), {}).get("days", JANELA_DOCUMENTOS_PADRAO)
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB

        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_JANELA_DOCUMENTOS)
        if item is None:
            # Banco legado sem o espelho: a maior janela por classe é o
            # teto coerente com o painel, nunca um valor escondido.
            return max(
                regra["days"] for regra in obter_regras_documentos(session).values()
            )
        return normalizar_janela_documentos_dias(item.valor)
    except Exception:
        # Uma falha de configuração não pode ampliar silenciosamente a coleta.
        return JANELA_DOCUMENTOS_PADRAO
    finally:
        if propria:
            session.close()


def definir_janela_documentos_dias(valor, session=None):
    """Legado (item 40): janela global reflete nos dias das duas classes.

    O painel configura dias por classe; este endpoint continua por
    compatibilidade e aplica o mesmo valor às duas, preservando os
    tipos — nunca salva um teto escondido que a coleta ignoraria ou
    que limitaria o que o painel configurou.
    """
    dias = normalizar_janela_documentos_dias(valor)
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB

        session = SessionDB()
    try:
        regras = obter_regras_documentos(session)
        for classe in regras:
            regras[classe] = {"days": dias, "types": list(regras[classe]["types"])}
        item = _gravar_regras(session, regras)
        session.commit()
        return {
            "days": dias,
            "updated_at": item.atualizado_em.isoformat() if item.atualizado_em else None,
        }
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()

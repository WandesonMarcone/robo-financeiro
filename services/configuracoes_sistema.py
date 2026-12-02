"""Leitura e gravação das configurações operacionais persistidas no Neon."""

from datetime import date, datetime
import json
import unicodedata

from pipeline_dados.banco_dados import ConfiguracaoSistema

CHAVE_JANELA_DOCUMENTOS = "janela_documentos_dias"
CHAVE_TIPOS_DOCUMENTOS = "tipos_documentos_coleta"
JANELA_DOCUMENTOS_PADRAO = 30
JANELA_DOCUMENTOS_MINIMA = 1
JANELA_DOCUMENTOS_MAXIMA = 365
# O acervo documental foi reiniciado em dezembro de 2026.
DATA_MINIMA_DOCUMENTAL = date(2026, 12, 1)

TIPOS_DOCUMENTOS_PADRAO = {
    "FII": ["Relatorio Gerencial", "Fato Relevante", "Informe Mensal", "Aviso aos Cotistas", "Demonstracoes Financeiras", "Rendimentos", "Apresentação Trimestral De Resultados", "Informe Trimestral", "Edital de Convocacao", "Boletim de Voto a Distancia"],
    "ACAO": ["Fato Relevante", "Aviso aos Acionistas", "Comunicado ao Mercado", "Demonstracoes Financeiras", "Apresentação de Resultados", "Edital de Convocacao", "Boletim de Voto a Distancia"],
}

def _sem_acentos(valor):
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    return "".join(c for c in texto if not unicodedata.combining(c)).strip().casefold()

def obter_tipos_documentos(session=None):
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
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
    permitidos = {k: list(dict.fromkeys(str(x).strip() for x in (tipos or {}).get(k, []) if str(x).strip())) for k in TIPOS_DOCUMENTOS_PADRAO}
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_TIPOS_DOCUMENTOS)
        valor = json.dumps(permitidos, ensure_ascii=False)
        if item is None:
            session.add(ConfiguracaoSistema(chave=CHAVE_TIPOS_DOCUMENTOS, valor=valor, descricao="Tipos de documentos aceitos na coleta oficial."))
        else:
            item.valor = valor
            item.atualizado_em = datetime.now()
        session.commit()
        return permitidos
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()

def tipo_documento_permitido(tipo, classe, session=None):
    alvo = _sem_acentos(tipo)
    return any(_sem_acentos(item) == alvo for item in obter_tipos_documentos(session).get(str(classe or "").upper(), []))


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


def obter_janela_documentos_dias(session=None):
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB

        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_JANELA_DOCUMENTOS)
        if item is None:
            return JANELA_DOCUMENTOS_PADRAO
        return normalizar_janela_documentos_dias(item.valor)
    except Exception:
        # Uma falha de configuração não pode ampliar silenciosamente a coleta.
        return JANELA_DOCUMENTOS_PADRAO
    finally:
        if propria:
            session.close()


def definir_janela_documentos_dias(valor, session=None):
    dias = normalizar_janela_documentos_dias(valor)
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB

        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_JANELA_DOCUMENTOS)
        if item is None:
            item = ConfiguracaoSistema(
                chave=CHAVE_JANELA_DOCUMENTOS,
                valor=str(dias),
                descricao="Janela máxima de coleta e processamento de documentos.",
            )
            session.add(item)
        else:
            item.valor = str(dias)
            item.atualizado_em = datetime.now()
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

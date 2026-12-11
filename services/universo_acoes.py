"""BD_Acoes autoriza a coleta; Neon mantém o histórico do universo."""
import re
from sqlalchemy import text

from services.empresas import (
    FONTE_VINCULO_PLANILHA,
    resolver_cnpj_ticker,
    vincular_ticker_a_empresa,
)

PADRAO = re.compile(r"[A-Z][A-Z0-9]{3}[0-9]{1,2}")
DDL = """CREATE TABLE IF NOT EXISTS universo_acoes_autorizadas (
ticker varchar(20) PRIMARY KEY,
sincronizado_em timestamptz NOT NULL DEFAULT now(),
ativo boolean NOT NULL DEFAULT true,
desativado_em timestamptz)"""

def normalizar_ticker_acao(v):
    t = str(v or "").strip().upper()
    return t if PADRAO.fullmatch(t) else None

def ler_planilha(planilha):
    tickers = {normalizar_ticker_acao(v) for v in planilha.worksheet("BD_Acoes").col_values(1)[1:]}
    tickers.discard(None)
    if not tickers:
        raise ValueError("BD_Acoes_vazia_ou_indisponivel")
    return tickers

def sincronizar_universo(sessao, tickers):
    if not tickers:
        raise ValueError("universo_vazio")
    sessao.execute(text(DDL))
    sessao.execute(text("""
        INSERT INTO universo_acoes_autorizadas(ticker,ativo,desativado_em)
        VALUES (:ticker,TRUE,NULL)
        ON CONFLICT(ticker) DO UPDATE SET
          sincronizado_em=now(),ativo=TRUE,desativado_em=NULL
    """),
                   [{"ticker":t} for t in sorted(tickers)])
    # A saída da lista oficial nunca apaga a identidade, cotações ou
    # documentos: somente encerra a autorização corrente de coleta.
    sessao.execute(text("""
        UPDATE universo_acoes_autorizadas
           SET ativo=FALSE,desativado_em=COALESCE(desativado_em,NOW())
         WHERE ativo=TRUE AND NOT (ticker = ANY(:tickers))
    """),{"tickers":sorted(tickers)})
    resultado_insert = sessao.execute(text("""
        INSERT INTO ativos(ticker,cnpj,tipo)
        SELECT ticker,NULL,'ACAO' FROM universo_acoes_autorizadas WHERE ativo=TRUE
        ON CONFLICT(ticker) DO NOTHING
        RETURNING ticker
    """))
    inseridos = (resultado_insert.scalars().all()
                 if resultado_insert is not None else [])
    # Modelo por empresa: vincula os tickers ativos que ainda não têm
    # empresa. Os que entram pela planilha chegam com CNPJ NULL; o
    # vínculo é pelo CNPJ resolvido na hora (cadastro ou irmão, Plano A)
    # ou pela raiz de 4 letras (Plano B, provisório). Nunca levanta
    # exceção e nunca bloqueia a sincronização.
    try:
        sem_vinculo = sessao.execute(text("""
            SELECT a.ticker FROM ativos a
            JOIN universo_acoes_autorizadas u
              ON u.ticker=a.ticker AND u.ativo=TRUE
            WHERE NOT EXISTS (
                SELECT 1 FROM empresa_ativos ea WHERE ea.ativo_id=a.id)
        """)).scalars().all()
    except Exception:
        sem_vinculo = []
    for ticker in sem_vinculo:
        try:
            cnpj = resolver_cnpj_ticker(sessao, ticker, "ACAO")
            vincular_ticker_a_empresa(sessao, ticker, cnpj=cnpj,
                                      fonte=FONTE_VINCULO_PLANILHA)
        except Exception:
            continue
    # Ação nova ganha fundamentos sem esperar o trimestre: quem acabou
    # de ser inserido em ativos entra na fila agora. O disparo da coleta
    # é do chamador (script/workflow com credencial); sem disparo, a
    # rodada diária de segurança coleta os inéditos. Devolve os tickers
    # novos para o chamador decidir o disparo.
    novos = sorted({str(t).strip().upper() for t in inseridos if t})
    if novos:
        from services.fila_fundamentos_acoes import enfileirar_fundamentos
        enfileirar_fundamentos(sessao, novos)
    return novos

def ler_universo_neon(sessao):
    if not sessao.execute(text("SELECT to_regclass('public.universo_acoes_autorizadas')")).scalar():
        return None
    return set(sessao.execute(text("SELECT ticker FROM universo_acoes_autorizadas WHERE ativo=TRUE")).scalars())

"""Persistencia idempotente de snapshots EOD nas tabelas existentes.

Nao cria tabelas, nao aplica migracoes e nao toca em
``indicadores_historico``, alertas, notificacoes ou documentos.

Regras:
* unique real ``(ativo_id, data_referencia)`` — uma linha por ativo por dia;
* ausencia/invalido vira omitido (NULL), nunca 0 sentinela;
* update nao substitui valor valido por ausencia;
* ticker sem ``ativos.id`` e ignorado (nada e inventado).
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pipeline_dados.banco_dados import Ativo
from pipeline_dados.conexao import obter_session_factory
from pipeline_dados.modelos_snapshots import SnapshotAcao, SnapshotFii

logger = logging.getLogger("robo.eod")

CAMPOS_META_UPDATE = ("data_coleta", "fonte", "url_origem", "fonte_primaria")

INDICADORES_ACAO = (
    "preco",
    "dy",
    "pl",
    "pvp",
    "p_ativo",
    "marg_bruta",
    "marg_ebit",
    "marg_liquida",
    "p_ebit",
    "ev_ebit",
    "div_liq_patrimonio",
    "psr",
    "p_cap_giro",
    "p_at_circ_liq",
    "liq_corrente",
    "roe",
    "roa",
    "roic",
    "cagr_rec_5a",
    "liq_media",
    "vpa",
    "lpa",
    "peg_ratio",
    "valor_mercado",
)

INDICADORES_FII = (
    "preco",
    "pvp",
    "dy",
    "qtd_imoveis",
    "liquidez",
    "vpa",
    "lucro_12m",
    "dividendo_mensal",
)


def _tem_indicador(payload, indicadores):
    return any(payload.get(nome) is not None for nome in indicadores)


def _aplicar_update(registro, payload, indicadores):
    for nome in CAMPOS_META_UPDATE:
        valor = payload.get(nome)
        if valor is not None:
            setattr(registro, nome, valor)
    for nome in indicadores:
        valor = payload.get(nome)
        if valor is not None:
            setattr(registro, nome, valor)


def _mapa_tickers(sessao, tickers):
    if not tickers:
        return {}
    normalizados = {str(t).strip().upper() for t in tickers if t}
    linhas = sessao.execute(
        select(Ativo.ticker, Ativo.id).where(Ativo.ticker.in_(normalizados))
    ).all()
    return {ticker.upper(): ativo_id for ticker, ativo_id in linhas}


def _upsert_lote(sessao, modelo, payloads, indicadores, data_referencia):
    gravados = 0
    omitidos_sem_ativo = []
    omitidos_sem_dados = []
    tickers = [p.get("ticker") for p in payloads]
    ids = _mapa_tickers(sessao, tickers)

    for payload in payloads:
        ticker = str(payload.get("ticker") or "").strip().upper()
        ativo_id = ids.get(ticker)
        if ativo_id is None:
            omitidos_sem_ativo.append(ticker)
            logger.info("EOD: ticker %s sem cadastro em ativos; omitido", ticker)
            continue
        if not _tem_indicador(payload, indicadores):
            omitidos_sem_dados.append(ticker)
            continue

        existente = sessao.execute(
            select(modelo).where(
                modelo.ativo_id == ativo_id,
                modelo.data_referencia == data_referencia,
            )
        ).scalar_one_or_none()

        if existente is None:
            novo = modelo(
                ativo_id=ativo_id,
                data_referencia=data_referencia,
                data_coleta=payload["data_coleta"],
                fonte=payload.get("fonte"),
                url_origem=payload.get("url_origem"),
                fonte_primaria=payload.get("fonte_primaria"),
            )
            for nome in indicadores:
                valor = payload.get(nome)
                if valor is not None:
                    setattr(novo, nome, valor)
            try:
                with sessao.begin_nested():
                    sessao.add(novo)
                    sessao.flush()
            except IntegrityError:
                existente = sessao.execute(
                    select(modelo).where(
                        modelo.ativo_id == ativo_id,
                        modelo.data_referencia == data_referencia,
                    )
                ).scalar_one()
                _aplicar_update(existente, payload, indicadores)
        else:
            _aplicar_update(existente, payload, indicadores)
        gravados += 1
    return gravados, omitidos_sem_ativo, omitidos_sem_dados


def persistir_snapshots(payloads_acoes, payloads_fiis, data_referencia, session_factory=None):
    """Grava os lotes EOD. Levanta excecao de banco para o chamador isolar."""
    fabrica = session_factory or obter_session_factory()
    resumo = {
        "acoes_gravadas": 0,
        "fiis_gravados": 0,
        "omitidos_sem_ativo": 0,
        "omitidos_sem_dados": 0,
        "tickers_sem_ativo": {"acoes": [], "fiis": []},
        "tickers_sem_dados": {"acoes": [], "fiis": []},
        "data_referencia": data_referencia,
    }
    sessao = fabrica()
    try:
        a_g, a_sa, a_sd = _upsert_lote(
            sessao, SnapshotAcao, payloads_acoes, INDICADORES_ACAO, data_referencia
        )
        f_g, f_sa, f_sd = _upsert_lote(
            sessao, SnapshotFii, payloads_fiis, INDICADORES_FII, data_referencia
        )
        sessao.commit()
        resumo["acoes_gravadas"] = a_g
        resumo["fiis_gravados"] = f_g
        resumo["omitidos_sem_ativo"] = len(a_sa) + len(f_sa)
        resumo["omitidos_sem_dados"] = len(a_sd) + len(f_sd)
        resumo["tickers_sem_ativo"] = {"acoes": a_sa, "fiis": f_sa}
        resumo["tickers_sem_dados"] = {"acoes": a_sd, "fiis": f_sd}
        return resumo
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()


def persistir_extracao_gerencial_fii(
    ticker, walt=None, alavancagem=None, fonte=None, url_origem=None,
    session_factory=None,
):
    """Atualiza WALT/alavancagem do relatório gerencial no Neon.

    Escreve somente na linha MAIS RECENTE já existente de ``snapshots_fiis``
    do FII (nunca cria linha nova) e somente os campos não nulos — um dado
    ausente no gerencial nunca apaga um valor válido. Inquilinos e vacância
    não têm coluna em ``snapshots_fiis`` e não entram aqui.
    """
    from datetime import datetime

    fabrica = session_factory or obter_session_factory()
    ticker = str(ticker or "").strip().upper()
    sessao = fabrica()
    try:
        ativo_id = sessao.execute(
            select(Ativo.id).where(Ativo.ticker == ticker)
        ).scalar_one_or_none()
        if ativo_id is None:
            return {"ticker": ticker, "atualizado": False, "motivo": "ticker sem cadastro em ativos"}
        registro = sessao.execute(
            select(SnapshotFii)
            .where(SnapshotFii.ativo_id == ativo_id)
            .order_by(SnapshotFii.data_referencia.desc())
            .limit(1)
        ).scalar_one_or_none()
        if registro is None:
            return {"ticker": ticker, "atualizado": False, "motivo": "sem snapshot_fiis para o ticker"}
        if walt is None and alavancagem is None:
            return {"ticker": ticker, "atualizado": False, "motivo": "nenhum valor para persistir"}
        if walt is not None:
            registro.walt = walt
        if alavancagem is not None:
            registro.alavancagem = alavancagem
        if fonte:
            registro.fonte = fonte
        if url_origem:
            registro.url_origem = url_origem
        registro.data_coleta = datetime.now()
        sessao.commit()
        return {
            "ticker": ticker,
            "atualizado": True,
            "data_referencia": registro.data_referencia.isoformat(),
            "walt": registro.walt,
            "alavancagem": registro.alavancagem,
        }
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()


def _normalizar_tipo(tipo):
    return str(getattr(tipo, "value", tipo) or "").upper()


def auditar_cobertura_snapshots(data_referencia, session_factory=None):
    """Compara o catálogo ativo com os snapshots do mesmo pregão.

    Não altera dados. A saída torna visível qualquer ticker cadastrado que não
    recebeu snapshot no dia, evitando tratar contagens agregadas como cobertura.
    """
    fabrica = session_factory or obter_session_factory()
    sessao = fabrica()
    try:
        ativos = sessao.execute(select(Ativo.ticker, Ativo.tipo)).all()
        esperados = {"acoes": set(), "fiis": set()}
        for ticker, tipo in ativos:
            chave = "acoes" if _normalizar_tipo(tipo) == "ACAO" else "fiis"
            esperados[chave].add(str(ticker).strip().upper())

        acoes_gravadas = {
            str(ticker).strip().upper()
            for (ticker,) in sessao.execute(
                select(Ativo.ticker)
                .join(SnapshotAcao, SnapshotAcao.ativo_id == Ativo.id)
                .where(SnapshotAcao.data_referencia == data_referencia)
            ).all()
        }
        fiis_gravados = {
            str(ticker).strip().upper()
            for (ticker,) in sessao.execute(
                select(Ativo.ticker)
                .join(SnapshotFii, SnapshotFii.ativo_id == Ativo.id)
                .where(SnapshotFii.data_referencia == data_referencia)
            ).all()
        }
        gravados = {"acoes": acoes_gravadas, "fiis": fiis_gravados}
        faltantes = {
            classe: sorted(esperados[classe] - gravados[classe])
            for classe in esperados
        }
        return {
            "data_referencia": data_referencia,
            "esperados": {classe: len(itens) for classe, itens in esperados.items()},
            "gravados": {classe: len(gravados[classe] & esperados[classe]) for classe in esperados},
            "faltantes": faltantes,
            "completa": not faltantes["acoes"] and not faltantes["fiis"],
        }
    finally:
        sessao.close()

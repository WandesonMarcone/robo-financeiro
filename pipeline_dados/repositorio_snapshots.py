"""Persistencia idempotente de snapshots EOD nas tabelas existentes.

Nao cria tabelas, nao aplica migracoes e nao toca em
``indicadores_historico``, alertas, notificacoes ou documentos.

Regras:
* unique real ``(ativo_id, data_referencia)`` — uma linha por ativo por dia;
* ausencia/invalido vira omitido (NULL), nunca 0 sentinela;
* update nao substitui valor valido por ausencia;
* ticker sem ``ativos.id`` e ignorado (nada e inventado).
* snapshot novo de FII carrega ``walt``/``alavancagem`` do ULTIMO valor
  conhecido do mesmo ativo quando o dia nasce sem eles (o diario de
  mercado nao preenche esses campos; so a extracao gerencial os escreve,
  e so quando a dupla checagem concorda). A busca e por campo e ignora
  linhas vazias no meio do caminho: se um dia nasceu sem os valores, a
  cadeia nao se quebra — o proximo dia volta a carregar o ultimo valor
  registrado. O carry-forward so reutiliza o ultimo valor registrado —
  nunca inventa dado novo. WALT nunca e carregado para fundo de papel
  (continua null; "N/A — fundo de papel" vive na planilha);
  alavancagem vale para todo FII, inclusive papel.
"""

import logging

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from modules.identidade_fiis import ticker_vigente_fii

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
    "div_liq_ebit",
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


def _marcar_observacoes(registro, payload):
    if isinstance(registro, SnapshotFii):
        if payload.get("walt") is not None:
            registro.walt_observado_em = registro.data_referencia
        if payload.get("alavancagem") is not None:
            registro.alavancagem_observada_em = registro.data_referencia


def _aplicar_update(registro, payload, indicadores):
    _marcar_observacoes(registro, payload)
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


def _eh_fundo_papel_tipo(tipo):
    """True quando o tipo (coluna B do BD_FIIs) identifica fundo de papel.

    Importacao tardia: services.extracao_gerencial_fiis importa este modulo
    de forma tardia, e importar no topo criaria ciclo. Tipo desconhecido,
    ausente ou ilegivel e fail-open (False), igual ao comportamento de
    ``eh_fundo_papel`` — o que protege o caso conhecido (tipo Papel) sem
    travar fundos cujo tipo ainda nao foi classificado.
    """
    if tipo is None:
        return False
    try:
        from services.extracao_gerencial_fiis import eh_fundo_papel
    except Exception:
        logger.warning(
            "carry-forward: nao foi possivel importar eh_fundo_papel"
        )
        return False
    try:
        return bool(eh_fundo_papel(tipo))
    except Exception:
        return False


def _buscar_ultimo_valor_conhecido(sessao, modelo, ativo_id, data_referencia, campo):
    """Ultimo valor nao nulo de ``campo`` antes da data de referencia.

    A busca ignora linhas vazias no meio do caminho: se um dia nasceu
    sem WALT/alavancagem (ex.: 07/12/2026, antes da correcao), o dia
    seguinte volta a carregar o ultimo valor registrado (ex.: 04/12).
    Olhar so a linha imediatamente anterior quebrava a cadeia para
    sempre depois de um unico dia vazio — foi o que aconteceu em
    producao entre 07/12 e 10/12/2026. A busca e por campo: WALT e
    alavancagem podem ter vindo de dias diferentes.
    """
    coluna = getattr(modelo, campo)
    origem = modelo.walt_observado_em if campo == "walt" else modelo.alavancagem_observada_em
    return sessao.execute(
        select(coluna, origem)
        .where(
            modelo.ativo_id == ativo_id,
            modelo.data_referencia < data_referencia,
            coluna.is_not(None),
        )
        .order_by(modelo.data_referencia.desc())
        .limit(1)
    ).one_or_none() or (None, None)


def _carregar_walt_alavancagem(novo, walt_anterior, alavancagem_anterior, tipo_fii=None):
    """Carrega WALT/alavancagem do ultimo valor conhecido na linha nova.

    So preenche campo que nasceu vazio; nunca substitui valor valido e
    nunca cria dado novo — so reutiliza o ultimo valor registrado. A
    alavancagem vale para todo FII (inclusive fundo de papel, onde ela
    existe e e extraida). O WALT nao se aplica a fundo de papel: quando
    o tipo identifica papel, o campo continua vazio mesmo que exista um
    valor antigo (defesa contra valor numerico anterior a trava de
    fundo de papel); no Neon o valor fica null, como a extracao
    gerencial ja faz — a marcacao "N/A — fundo de papel" vive na
    planilha.
    """
    if getattr(novo, "alavancagem", None) is None and alavancagem_anterior is not None:
        novo.alavancagem = alavancagem_anterior
    if getattr(novo, "walt", None) is None and walt_anterior is not None:
        if not _eh_fundo_papel_tipo(tipo_fii):
            novo.walt = walt_anterior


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
            if modelo is SnapshotFii:
                # O diario de mercado nao preenche walt/alavancagem: sem
                # isso a linha nova do dia nasce com os dois vazios e o
                # dado some no dia seguinte. Carrega o ultimo valor
                # conhecido do mesmo ativo (nunca inventa valor novo),
                # buscando por campo e ignorando dias vazios no meio.
                walt_anterior, data_walt = _buscar_ultimo_valor_conhecido(
                    sessao, modelo, ativo_id, data_referencia, "walt"
                )
                alavancagem_anterior, data_alav = _buscar_ultimo_valor_conhecido(
                    sessao, modelo, ativo_id, data_referencia, "alavancagem"
                )
                _marcar_observacoes(novo, payload)
                _carregar_walt_alavancagem(
                    novo, walt_anterior, alavancagem_anterior,
                    tipo_fii=payload.get("tipo_fii"),
                )
                if novo.walt is not None and payload.get("walt") is None:
                    novo.walt_observado_em = data_walt
                if novo.alavancagem is not None and payload.get("alavancagem") is None:
                    novo.alavancagem_observada_em = data_alav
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
            registro.walt_observado_em = datetime.now().date()
        if alavancagem is not None:
            registro.alavancagem = alavancagem
            registro.alavancagem_observada_em = datetime.now().date()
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
    Tickers sem nenhuma cotação no mercado (códigos extintos, ex. BSLI3/BSLI4
    após a suspensão do BRB na CVM) são listados à parte em ``sem_cotacao`` e
    não contam como faltantes: não há preço a persistir para eles.
    """
    fabrica = session_factory or obter_session_factory()
    sessao = fabrica()
    try:
        ativos = sessao.execute(select(Ativo.ticker, Ativo.tipo)).all()
        esperados = {"acoes": set(), "fiis": set()}
        trocas_esperadas = set()
        for ticker, tipo in ativos:
            chave = "acoes" if _normalizar_tipo(tipo) == "ACAO" else "fiis"
            ticker = str(ticker).strip().upper()
            if chave == "fiis":
                vigente = ticker_vigente_fii(ticker, data_referencia)
                if vigente != ticker:
                    trocas_esperadas.add(vigente)
                ticker = vigente
            esperados[chave].add(ticker)

        # Tickers sem nenhuma cotação no mercado (nunca tiveram linha em
        # `mercado_cotacoes_eod`): códigos extintos/suspensos, sem preço a
        # persistir — a checagem não pode exigir snapshot deles. São
        # listados à parte (`sem_cotacao`) e não contam como faltantes.
        # Se voltarem a negociar, a importação das 02:00 grava a cotação
        # e eles voltam a ser esperados automaticamente.
        sem_cotacao = {"acoes": [], "fiis": []}
        try:
            com_cotacao = {
                str(ticker).strip().upper()
                for (ticker,) in sessao.execute(
                    text("SELECT DISTINCT ticker FROM mercado_cotacoes_eod")
                ).all()
            }
            for classe in esperados:
                sem_cotacao[classe] = sorted(esperados[classe] - com_cotacao)
                if classe == "fiis":
                    # O sucessor de uma identidade conhecida continua
                    # esperado, mesmo se a migração/cotação ainda faltar.
                    sem_cotacao[classe] = [t for t in sem_cotacao[classe]
                                           if t not in trocas_esperadas]
                esperados[classe] -= set(sem_cotacao[classe])
        except Exception as exc:
            logger.warning(
                "cobertura EOD: sem histórico de cotações (%s); "
                "segue sem tolerância.", type(exc).__name__)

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
        # Faltante sem cotação NA DATA: na rodada das 19:15 a importação
        # do mercado amplo (02:00 do dia seguinte) ainda não gravou o
        # pregão, então o órfão fora da planilha não tinha de onde tirar
        # o fechamento — não é falha da coleta, é espera pela importação.
        # Faltante COM cotação na data é falha de verdade: a completude
        # dos órfãos deveria ter gravado o snapshot.
        sem_cotacao_na_data = {"acoes": [], "fiis": []}
        try:
            cotacao_na_data = {
                str(ticker).strip().upper()
                for (ticker,) in sessao.execute(
                    text("SELECT ticker FROM mercado_cotacoes_eod "
                         "WHERE data_referencia=:dia"),
                    {"dia": data_referencia},
                ).all()
            }
            for classe in faltantes:
                sem_cotacao_na_data[classe] = [
                    ticker for ticker in faltantes[classe]
                    if ticker not in cotacao_na_data
                ]
        except Exception as exc:
            logger.warning(
                "cobertura EOD: cotação da data indisponível (%s); "
                "segue sem tolerância de importação pendente.",
                type(exc).__name__)
        return {
            "data_referencia": data_referencia,
            "esperados": {classe: len(itens) for classe, itens in esperados.items()},
            "gravados": {classe: len(gravados[classe] & esperados[classe]) for classe in esperados},
            "faltantes": faltantes,
            "faltantes_sem_cotacao_na_data": sem_cotacao_na_data,
            "sem_cotacao": sem_cotacao,
            "completa": not faltantes["acoes"] and not faltantes["fiis"],
        }
    finally:
        sessao.close()

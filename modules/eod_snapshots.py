"""Leitura do catalogo completo das abas e montagem dos payloads EOD.

Nao coleta fontes externas. Nao grava no Google Sheets. A persistencia no
Neon e opcional, isolada e desligada por padrao (``EOD_SNAPSHOTS``).
"""

import logging
import os
import time
from datetime import date, datetime

import pytz

import config
from modules.identidade_fiis import ticker_vigente_fii
from modules.indicadores_endividamento import divida_liquida_ebit_fundamentus
from modules.calendario_pregao import eh_dia_pregao, ultimo_pregao_antes, ultimo_pregao_ate
from modules.resiliencia_planilha import executar_com_retentativa
from modules.utils import converter_numero, eh_valido
from services.unidade_cotacao import fator_cotacao, FONTES_UNITARIAS

logger = logging.getLogger("robo.eod")

ABA_ACOES = "BD_Acoes"
ABA_FIIS = "BD_FIIs"
FUSO_SP = "America/Sao_Paulo"
FONTE_SHEETS = "Google Sheets"
# Origem do fechamento usado no snapshot mínimo de um órfão (ticker do
# sistema fora da planilha): a importação das 02:00 já grava o pregão de
# todo o mercado em `mercado_cotacoes_eod`.
FONTE_COTACAO_EOD = "mercado_cotacoes_eod"
HORA_FECHAMENTO_EOD = 18

# Indices 0-based das abas, alinhados ao scraper (A=0).
# Colunas sem correspondente no Neon nao entram no mapa.
MAPA_ACOES = {
    "preco": 2,
    "dy": 3,
    "pl": 5,
    "pvp": 6,
    "p_ativo": 7,
    "marg_bruta": 8,
    "marg_ebit": 9,
    "marg_liquida": 10,
    "p_ebit": 11,
    "ev_ebit": 12,
    "div_liq_ebit": 13,
    "div_liq_patrimonio": 14,
    "psr": 15,
    "p_cap_giro": 16,
    "p_at_circ_liq": 17,
    "liq_corrente": 18,
    "roe": 19,
    "roa": 20,
    "roic": 21,
    "cagr_rec_5a": 25,
    "liq_media": 27,
    "vpa": 28,
    "lpa": 29,
    "peg_ratio": 30,
    "valor_mercado": 31,
}

MAPA_FIIS = {
    "preco": 3,
    "pvp": 5,
    "dy": 6,
    "qtd_imoveis": 8,
    "liquidez": 12,
    "vpa": 14,
    "lucro_12m": 15,
    "dividendo_mensal": 16,
}

CAMPOS_PRECO_POSITIVO = frozenset({"preco", "pvp"})
CAMPOS_INTEIRO = frozenset({"qtd_imoveis"})


def data_coleta_naive(agora_dt):
    """Timestamp de coleta sem tz, alinhado a coluna timestamp without time zone."""
    if agora_dt is None:
        return datetime.utcnow()
    if getattr(agora_dt, "tzinfo", None) is not None:
        return agora_dt.replace(tzinfo=None)
    return agora_dt


def eod_habilitado():
    return str(os.environ.get("EOD_SNAPSHOTS", "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _agora_sp(agora_dt=None):
    if agora_dt is None:
        return datetime.now(pytz.timezone(FUSO_SP))
    if getattr(agora_dt, "tzinfo", None) is None:
        return pytz.timezone(FUSO_SP).localize(agora_dt)
    return agora_dt.astimezone(pytz.timezone(FUSO_SP))


def data_referencia_eod(agora_dt=None):
    """Data do pregao em America/Sao_Paulo, nao a data civil da madrugada.

    Antes das 18:00, o ultimo pregao encerrado e o pregao anterior.
    Fim de semana e feriado B3 recuam para o ultimo pregao real —
    snapshot nunca e datado de dia sem negociacao (24-25/12/2026
    gravaram preco repetido datado do feriado).
    """
    agora_dt = _agora_sp(agora_dt)
    dia = agora_dt.date() if hasattr(agora_dt, "date") else date.today()
    if agora_dt.hour < HORA_FECHAMENTO_EOD:
        return ultimo_pregao_antes(dia)
    return ultimo_pregao_ate(dia)


def eod_apos_fechamento(agora_dt=None):
    """True em dia de pregao apos 18:00 BRT (janela de snapshot EOD).

    Em feriado/fim de semana nao ha fechamento novo: quem chama omite a
    persistencia em vez de datar snapshot do dia sem negociacao. A
    contingencia (scripts/persistir_fechamento_eod.py) ancora o
    instante no pregao de referencia, entao rodada atrasada de sabado
    continua gravando o fechamento de sexta.
    """
    agora_dt = _agora_sp(agora_dt)
    if not eh_dia_pregao(agora_dt.date()):
        return False
    return agora_dt.hour >= HORA_FECHAMENTO_EOD


def _celula(linha, indice):
    if indice < 0 or indice >= len(linha):
        return None
    return linha[indice]


def _numero_ou_nulo(bruto, exigir_positivo=False):
    numero = converter_numero(bruto)
    if not eh_valido(numero):
        return None
    if exigir_positivo and not (numero > 0):
        return None
    return numero


def _inteiro_ou_nulo(bruto):
    numero = _numero_ou_nulo(bruto)
    if numero is None:
        return None
    return int(round(numero))


def _indicadores_da_linha(linha, mapa):
    saida = {}
    for campo, indice in mapa.items():
        bruto = _celula(linha, indice)
        if campo in CAMPOS_INTEIRO:
            valor = _inteiro_ou_nulo(bruto)
        else:
            valor = _numero_ou_nulo(
                bruto, exigir_positivo=(campo in CAMPOS_PRECO_POSITIVO)
            )
        if valor is not None:
            saida[campo] = valor
    return saida


def _payload_meta(ticker, agora_dt):
    return {
        "ticker": ticker,
        "data_coleta": data_coleta_naive(agora_dt),
        "fonte": FONTE_SHEETS,
        "url_origem": getattr(config, "SPREADSHEET_URL", None),
        "fonte_primaria": FONTE_SHEETS,
    }


def _ticker_da_linha(linha):
    if not linha:
        return ""
    bruto = str(linha[0]).strip().upper()
    if not bruto:
        return ""
    if bruto.replace(",", "").replace(".", "").isnumeric():
        return ""
    return bruto


def montar_payloads_acoes(linhas, agora_dt=None):
    payloads = []
    for linha in linhas[1:]:
        ticker = _ticker_da_linha(linha)
        if not ticker:
            continue
        if fator_cotacao(ticker) > 1:
            # A planilha pode conservar preço pelo lote e múltiplos
            # antigos se a coleta especial não conseguiu confirmar a
            # unidade. AG não é prova dessa unidade. EOD desse papel
            # vem somente do fechamento canônico exato do pregão,
            # pela completude abaixo/importação das 02h.
            logger.info("EOD snapshots: %s somente via fechamento unitario canonico", ticker)
            continue
        payload = _payload_meta(ticker, agora_dt)
        payload.update(_indicadores_da_linha(linha, MAPA_ACOES))
        # Durante a transição ainda há linhas legadas com N copiando O.
        # Não grave N se não for verificável pelos múltiplos da MESMA
        # linha (L/M, ambos Fundamentus). Não reconstrói N ausente.
        esperado = divida_liquida_ebit_fundamentus(
            payload.get("p_ebit"), payload.get("ev_ebit"))
        informado = payload.get("div_liq_ebit")
        if informado is not None and (
            esperado is None or abs(informado - esperado) > 1e-6
        ):
            payload.pop("div_liq_ebit")
        payloads.append(payload)
    return payloads


def montar_payloads_fiis(linhas, agora_dt=None, referencia=None):
    payloads = []
    referencia = referencia or data_referencia_eod(agora_dt)
    vistos = set()
    for linha in linhas[1:]:
        ticker = _ticker_da_linha(linha)
        if not ticker or ticker_vigente_fii(ticker, referencia) != ticker or ticker in vistos:
            continue
        vistos.add(ticker)
        payload = _payload_meta(ticker, agora_dt)
        payload.update(_indicadores_da_linha(linha, MAPA_FIIS))
        # Coluna B (indice 1) = Tipo do FII. Vai junto para a trava de
        # fundo de papel do carry-forward de WALT (nunca carregar WALT
        # numerico para fundo de papel). Nao e indicador: nao entra no MAPA.
        tipo = _celula(linha, 1)
        if tipo is not None and str(tipo).strip():
            payload["tipo_fii"] = str(tipo).strip()
        payloads.append(payload)
    return payloads


def _ler_aba(planilha, nome, sleep=time.sleep):
    aba = executar_com_retentativa(
        lambda: planilha.worksheet(nome),
        f"Abertura da aba {nome}", sleep=sleep,
    )
    return executar_com_retentativa(
        aba.get_all_values, f"Leitura da aba {nome}", sleep=sleep,
    )


def _completar_orfaos(sessao, payloads_acoes, payloads_fiis, data_ref,
                    agora_dt=None):
    """Acrescenta aos payloads os tickers do sistema fora da planilha.

    A noturna cobre TODOS os ativos do sistema (``ativos``), não só a
    planilha: a checagem EOD (``auditar_cobertura_snapshots``) já espera
    esse universo (122 ações / 35 FIIs) e falhava porque os órfãos (em
    ``ativos``, fora da planilha — 25 em 10/12/2026) nunca ganhavam
    snapshot. O órfão ganha um snapshot mínimo com o fechamento do dia,
    lido de ``mercado_cotacoes_eod`` (a importação das 02:00 já grava o
    pregão de todo o mercado). Só o preço entra — os demais indicadores
    ficam para quando a reconciliação do garimpo criar a linha do ticker
    na planilha (``services/reconciliacao_planilha.py``: órfão com
    cotação recente entra na fila de novatas independente do filtro de
    oportunidade; o rodízio da noturna continua lendo a planilha, porque
    ele escreve os indicadores nas linhas dela). Sem cotação no dia, o
    ticker continua sem snapshot
    (não se inventa preço) e a checagem lista a falta como antes.
    Nunca levanta exceção: em falha, devolve os payloads como estavam
    (a cobertura não piora). Devolve (adicionados_acoes, adicionados_fiis).
    """
    try:
        from sqlalchemy import text

        from services.empresas import universo_sistema

        universo = universo_sistema(sessao)
        if not universo["acoes"] and not universo["fiis"]:
            return 0, 0
        cotacoes = {}
        for ticker, fechamento, classe, fonte in sessao.execute(
            text("SELECT ticker, fechamento, classe, fonte FROM mercado_cotacoes_eod "
                 "WHERE data_referencia=:dia"),
            {"dia": data_ref},
        ).all():
            try:
                preco = float(fechamento)
            except (TypeError, ValueError):
                continue
            ticker = str(ticker).strip().upper()
            if fator_cotacao(ticker) > 1 and (
                classe != "ACAO" or fonte not in FONTES_UNITARIAS or not eh_valido(preco)
            ):
                # Só o instrumento especial exige a origem unitária
                # comprovada: mantém o caminho legado dos demais.
                continue
            if preco > 0:
                cotacoes[ticker] = preco
        adicionados = {"acoes": 0, "fiis": 0}
        for chave, payloads in (("acoes", payloads_acoes),
                                ("fiis", payloads_fiis)):
            presentes = {str(p.get("ticker") or "").strip().upper()
                         for p in payloads}
            for ticker in universo[chave]:
                if chave == "fiis" and ticker_vigente_fii(ticker, data_ref) != ticker:
                    continue
                if ticker in presentes or ticker not in cotacoes:
                    continue
                payload = _payload_meta(ticker, agora_dt)
                payload["fonte"] = FONTE_COTACAO_EOD
                payload["fonte_primaria"] = FONTE_COTACAO_EOD
                payload["url_origem"] = None
                payload["preco"] = cotacoes[ticker]
                payloads.append(payload)
                adicionados[chave] += 1
        if adicionados["acoes"] or adicionados["fiis"]:
            logger.info(
                "EOD snapshots: órfãos completados a partir de %s: "
                "ações=%s FIIs=%s data=%s",
                FONTE_COTACAO_EOD, adicionados["acoes"],
                adicionados["fiis"], data_ref,
            )
        return adicionados["acoes"], adicionados["fiis"]
    except Exception as exc:
        logger.warning("EOD snapshots: órfãos não completados (%s); "
                       "segue só com a planilha.", type(exc).__name__)
        return 0, 0


def completar_orfaos_eod(data_ref, session_factory=None, agora_dt=None):
    """Completa snapshots dos órfãos com a cotação já importada.

    Dono da completude é a importação das 02:00 (mercado amplo): é ela
    que grava ``mercado_cotacoes_eod`` do pregão. Antes, quem completava
    era uma rodada duplicada qualquer do dia seguinte relendo a
    planilha — quando ela rodava intradiário ou os índices não
    confirmavam, os órfãos ficavam sem snapshot (14–15/12/2026).
    Só entram tickers de ``ativos`` SEM snapshot na data e COM cotação
    na data; snapshot existente nunca é tocado. Idempotente e
    best-effort: falha devolve zeros com o tipo do erro, sem derrubar
    quem chamou.
    """
    try:
        fabrica = session_factory
        if fabrica is None:
            from pipeline_dados.conexao import obter_session_factory

            fabrica = obter_session_factory()
        sessao = fabrica()
        try:
            from sqlalchemy import text

            presentes = {"acoes": [], "fiis": []}
            for chave, tabela in (("acoes", "snapshots_acoes"),
                                  ("fiis", "snapshots_fiis")):
                presentes[chave] = [
                    {"ticker": str(ticker).strip().upper()}
                    for (ticker,) in sessao.execute(text(
                        f"SELECT a.ticker FROM {tabela} s "
                        "JOIN ativos a ON a.id = s.ativo_id "
                        "WHERE s.data_referencia = :dia"),
                        {"dia": data_ref}).all()
                ]
            payloads_acoes = list(presentes["acoes"])
            payloads_fiis = list(presentes["fiis"])
            _completar_orfaos(sessao, payloads_acoes, payloads_fiis,
                              data_ref, agora_dt)
            novos_acoes = payloads_acoes[len(presentes["acoes"]):]
            novos_fiis = payloads_fiis[len(presentes["fiis"]):]
        finally:
            sessao.close()
        if not novos_acoes and not novos_fiis:
            return {"acoes": 0, "fiis": 0}
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        resumo = persistir_snapshots(
            novos_acoes, novos_fiis, data_ref,
            session_factory=session_factory)
        return {"acoes": resumo.get("acoes_gravadas", 0),
                "fiis": resumo.get("fiis_gravados", 0)}
    except Exception as exc:
        logger.warning(
            "EOD snapshots: órfãos não completados na importação (%s).",
            type(exc).__name__)
        return {"acoes": 0, "fiis": 0, "erro": type(exc).__name__}


def persistir_catalogo_sheets(planilha, agora_dt=None, session_factory=None):
    """Le o catalogo completo das abas e tenta gravar no Neon.

    Qualquer falha e registrada e devolvida; nao propaga para o chamador.
    """
    try:
        linhas_acoes = _ler_aba(planilha, ABA_ACOES)
        linhas_fiis = _ler_aba(planilha, ABA_FIIS)
        data_ref = data_referencia_eod(agora_dt)
        payloads_acoes = montar_payloads_acoes(linhas_acoes, agora_dt)
        payloads_fiis = montar_payloads_fiis(linhas_fiis, agora_dt, data_ref)
        # Noturna cobre o sistema inteiro: completa os tickers de
        # `ativos` que não estão na planilha com o fechamento do dia
        # (best-effort; sem ele, segue só com a planilha).
        try:
            fabrica = session_factory
            if fabrica is None:
                from pipeline_dados.conexao import obter_session_factory

                fabrica = obter_session_factory()
            sessao_orfaos = fabrica()
            try:
                _completar_orfaos(sessao_orfaos, payloads_acoes,
                                  payloads_fiis, data_ref, agora_dt)
            finally:
                sessao_orfaos.close()
        except Exception as exc:
            logger.warning("EOD snapshots: universo do sistema indisponível "
                           "(%s); segue só com a planilha.",
                           type(exc).__name__)
        from pipeline_dados.repositorio_snapshots import persistir_snapshots

        resumo = persistir_snapshots(
            payloads_acoes,
            payloads_fiis,
            data_ref,
            session_factory=session_factory,
        )
        logger.info(
            "EOD snapshots: acoes=%s fiis=%s omitidos_sem_ativo=%s "
            "omitidos_sem_dados=%s data=%s",
            resumo.get("acoes_gravadas"),
            resumo.get("fiis_gravados"),
            resumo.get("omitidos_sem_ativo"),
            resumo.get("omitidos_sem_dados"),
            resumo.get("data_referencia"),
        )
        return resumo
    except Exception as exc:
        nome = type(exc).__name__
        if nome == "BancoNaoConfiguradoError":
            logger.warning(
                "EOD snapshots: DATABASE_URL ausente; persistencia omitida"
            )
            return None
        logger.error(
            "EOD snapshots: falha na persistencia (Sheets nao afetado): %s",
            nome,
        )
        return None


def tentar_persistir_eod(planilha, agora_dt=None, session_factory=None):
    """Ponto unico chamado pelo app. No-op se a flag nao estiver ligada."""
    if not eod_habilitado():
        return None
    if not eod_apos_fechamento(agora_dt):
        logger.info(
            "EOD snapshots: fora da janela pos-fechamento; persistencia omitida"
        )
        return None
    return persistir_catalogo_sheets(
        planilha, agora_dt=agora_dt, session_factory=session_factory
    )

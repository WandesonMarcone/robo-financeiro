"""Persistência EOD: a noturna cobre TODOS os ativos do sistema.

A checagem de cobertura (``auditar_cobertura_snapshots``) já espera
todos os tickers de ``ativos`` (122 ações / 35 FIIs), mas a persistência
só escrevia snapshots para os tickers da planilha (97/34) — os 25
órfãos ficavam de fora e a checagem falhava. ``_completar_orfaos``
acrescenta aos payloads os tickers de ``ativos`` fora da planilha, com
o fechamento do dia lido de ``mercado_cotacoes_eod``. E tickers sem
nenhuma cotação no mercado (códigos extintos, ex. BSLI3/BSLI4) são
listados à parte pela checagem (``sem_cotacao``) e não contam como
faltantes. Tudo em SQLite em memória, sem tocar no Neon nem na
planilha real.
"""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

import pipeline_dados.repositorio_snapshots as repo_snapshots
from modules.eod_snapshots import (
    FONTE_COTACAO_EOD,
    _completar_orfaos,
    completar_orfaos_eod,
    persistir_catalogo_sheets,
)
from pipeline_dados.banco_dados import Ativo, Base, TipoAtivo
from pipeline_dados.modelos_snapshots import (
    BaseSnapshots,
    SnapshotAcao,
    SnapshotFii,
)
from pipeline_dados.repositorio_snapshots import auditar_cobertura_snapshots

AGORA = datetime(2026, 12, 11, 20, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
DIA = date(2026, 12, 11)


def _engine_com_ativos_e_cotacoes():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY,"
            " ticker TEXT UNIQUE, cnpj TEXT, tipo TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE mercado_cotacoes_eod (data_referencia DATE,"
            " classe TEXT, ticker TEXT, fechamento NUMERIC,"
            " variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC,"
            " fonte TEXT)")
        conn.exec_driver_sql(
            "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
            " ('PETR3', '33000167000101', 'ACAO'),"
            " ('PETR4', '33000167000101', 'ACAO'),"
            " ('VALE3', '33592510000154', 'ACAO'),"
            " ('ASAI3', NULL, 'ACAO'),"
            " ('MXRF11', '12345678000199', 'FII'),"
            " ('RZTR11', NULL, 'FII')")
        conn.exec_driver_sql(
            "INSERT INTO mercado_cotacoes_eod"
            " (data_referencia, classe, ticker, fechamento) VALUES"
            " ('2026-12-11', 'ACAO', 'PETR4', 41.18),"
            " ('2026-12-11', 'ACAO', 'ASAI3', 5.55),"
            " ('2026-12-11', 'FII', 'RZTR11', 9.87)")
    return engine


def _meta(ticker):
    return {"ticker": ticker, "data_coleta": datetime(2026, 12, 11, 20, 0),
            "fonte": "Google Sheets", "url_origem": "http://planilha",
            "fonte_primaria": "Google Sheets", "preco": 46.56}


class CompletarOrfaosTest(unittest.TestCase):
    def test_orfao_com_cotacao_ganha_snapshot_minimo(self):
        engine = _engine_com_ativos_e_cotacoes()
        with Session(engine) as sessao:
            payloads_acoes = [_meta("PETR3")]
            payloads_fiis = [_meta("MXRF11")]
            n_acoes, n_fiis = _completar_orfaos(
                sessao, payloads_acoes, payloads_fiis, DIA, AGORA)
        self.assertEqual((n_acoes, n_fiis), (2, 1))
        por_ticker = {p["ticker"]: p for p in payloads_acoes}
        self.assertEqual(por_ticker["PETR4"]["preco"], 41.18)
        self.assertEqual(por_ticker["PETR4"]["fonte"], FONTE_COTACAO_EOD)
        self.assertIsNone(por_ticker["PETR4"]["url_origem"])
        self.assertEqual(por_ticker["ASAI3"]["preco"], 5.55)
        # PETR3 já estava nos payloads: não duplica.
        self.assertEqual(
            [p["ticker"] for p in payloads_acoes].count("PETR3"), 1)
        # VALE3 é órfão sem cotação no dia: continua sem snapshot.
        self.assertNotIn("VALE3", por_ticker)
        por_ticker_fiis = {p["ticker"]: p for p in payloads_fiis}
        self.assertEqual(por_ticker_fiis["RZTR11"]["preco"], 9.87)

    def test_sem_cotacao_no_dia_nada_muda(self):
        engine = _engine_com_ativos_e_cotacoes()
        with Session(engine) as sessao:
            payloads_acoes = [_meta("PETR3")]
            payloads_fiis = []
            n_acoes, n_fiis = _completar_orfaos(
                sessao, payloads_acoes, payloads_fiis,
                date(2026, 12, 10), AGORA)
        self.assertEqual((n_acoes, n_fiis), (0, 0))
        self.assertEqual(len(payloads_acoes), 1)

    def test_falha_na_leitura_nao_piora_a_cobertura(self):
        engine = create_engine("sqlite:///:memory:")
        with Session(engine) as sessao:
            payloads_acoes = [_meta("PETR3")]
            # Sem as tabelas: best-effort, devolve os payloads intactos.
            n_acoes, n_fiis = _completar_orfaos(
                sessao, payloads_acoes, [], DIA, AGORA)
        self.assertEqual((n_acoes, n_fiis), (0, 0))
        self.assertEqual(len(payloads_acoes), 1)


class CompletarOrfaosEodTest(unittest.TestCase):
    def test_importacao_completa_so_quem_esta_sem_snapshot(self):
        # Regressão 14–15/12/2026: órfãos dependiam de rodada duplicada
        # do dia seguinte; a completude agora é da importação das 02:00.
        engine = _engine_com_auditoria()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO mercado_cotacoes_eod"
                " (data_referencia, classe, ticker, fechamento) VALUES"
                " ('2026-12-11', 'ACAO', 'VALE3', 71.00)")
        resultado = completar_orfaos_eod(
            DIA, session_factory=lambda: Session(engine), agora_dt=AGORA)
        self.assertEqual(resultado, {"acoes": 1, "fiis": 0})
        with Session(engine) as sessao:
            linhas = sessao.execute(
                select(Ativo.ticker, SnapshotAcao.preco, SnapshotAcao.fonte)
                .join(SnapshotAcao, SnapshotAcao.ativo_id == Ativo.id)
                .where(SnapshotAcao.data_referencia == DIA)).all()
        por_ticker = {t: (float(p), f) for t, p, f in linhas}
        # VALE3 ganhou snapshot mínimo da cotação importada...
        self.assertEqual(por_ticker["VALE3"], (71.00, FONTE_COTACAO_EOD))
        # ...e o snapshot da planilha de PETR3 não foi tocado.
        self.assertEqual(por_ticker["PETR3"][0], 46.56)
        self.assertNotEqual(por_ticker["PETR3"][1], FONTE_COTACAO_EOD)
        # Idempotente: rodar de novo não completa nem duplica nada.
        de_novo = completar_orfaos_eod(
            DIA, session_factory=lambda: Session(engine), agora_dt=AGORA)
        self.assertEqual(de_novo, {"acoes": 0, "fiis": 0})


class PlanilhaFake:
    def __init__(self, abas):
        self.abas = abas

    def worksheet(self, nome):
        linhas = self.abas[nome]

        class Aba:
            def get_all_values(self):
                return linhas

        return Aba()


class PersistirCatalogoSheetsTest(unittest.TestCase):
    def test_persistir_inclui_orfaos_com_cotacao(self):
        engine = _engine_com_ativos_e_cotacoes()
        recebidos = {}

        def _fake_persistir(payloads_acoes, payloads_fiis, data_ref,
                            session_factory=None):
            recebidos["acoes"] = [p["ticker"] for p in payloads_acoes]
            recebidos["fiis"] = [p["ticker"] for p in payloads_fiis]
            recebidos["data"] = data_ref
            return {"acoes_gravadas": len(payloads_acoes),
                    "fiis_gravados": len(payloads_fiis),
                    "omitidos_sem_ativo": 0, "omitidos_sem_dados": 0}

        planilha = PlanilhaFake({
            "BD_Acoes": [["TICKER", "", "PRECO"],
                         ["PETR3", "", "46,56"],
                         ["VALE3", "", "70,10"]],
            "BD_FIIs": [["TICKER", "", "", "PRECO"],
                        ["MXRF11", "", "", "10,50"]],
        })
        original = repo_snapshots.persistir_snapshots
        repo_snapshots.persistir_snapshots = _fake_persistir
        try:
            resumo = persistir_catalogo_sheets(
                planilha, AGORA, session_factory=lambda: Session(engine))
        finally:
            repo_snapshots.persistir_snapshots = original
        self.assertEqual(resumo["acoes_gravadas"], 4)
        self.assertEqual(resumo["fiis_gravados"], 2)
        self.assertEqual(recebidos["data"], DIA)
        self.assertIn("PETR4", recebidos["acoes"])
        self.assertIn("ASAI3", recebidos["acoes"])
        self.assertIn("RZTR11", recebidos["fiis"])


def _engine_com_auditoria():
    """Ativos + snapshots + cotações para ``auditar_cobertura_snapshots``.

    PETR3/MXRF11 têm snapshot no dia e cotação; VALE3 tem cotação
    (só no dia anterior) mas não tem snapshot no dia — falta de verdade;
    BSLI3/RZTR11 nunca tiveram cotação em ``mercado_cotacoes_eod`` —
    códigos sem preço no mercado, não contam como faltantes.
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[Ativo.__table__])
    BaseSnapshots.metadata.create_all(
        engine, tables=[SnapshotAcao.__table__, SnapshotFii.__table__])
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE mercado_cotacoes_eod (data_referencia DATE,"
            " classe TEXT, ticker TEXT, fechamento NUMERIC,"
            " variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC,"
            " fonte TEXT)")
        conn.exec_driver_sql(
            "INSERT INTO mercado_cotacoes_eod"
            " (data_referencia, classe, ticker, fechamento) VALUES"
            " ('2026-12-11', 'ACAO', 'PETR3', 46.56),"
            " ('2026-12-10', 'ACAO', 'VALE3', 70.10),"
            " ('2026-12-11', 'FII', 'MXRF11', 10.50)")
    with Session(engine) as sessao:
        sessao.add_all([
            Ativo(ticker="PETR3", cnpj="33000167000101",
                  tipo=TipoAtivo.ACAO),
            Ativo(ticker="VALE3", cnpj="33592510000154",
                  tipo=TipoAtivo.ACAO),
            Ativo(ticker="BSLI3", cnpj="00000208000100",
                  tipo=TipoAtivo.ACAO),
            Ativo(ticker="MXRF11", cnpj="12345678000199",
                  tipo=TipoAtivo.FII),
            Ativo(ticker="RZTR11", cnpj=None, tipo=TipoAtivo.FII),
        ])
        sessao.commit()
        ids = {ticker: ativo_id for ativo_id, ticker in sessao.execute(
            select(Ativo.id, Ativo.ticker)).all()}
        sessao.add_all([
            SnapshotAcao(ativo_id=ids["PETR3"], data_referencia=DIA,
                         data_coleta=datetime(2026, 12, 11, 20, 0),
                         preco=46.56),
            SnapshotFii(ativo_id=ids["MXRF11"], data_referencia=DIA,
                        data_coleta=datetime(2026, 12, 11, 20, 0),
                        preco=10.50),
        ])
        sessao.commit()
    return engine


class AuditarCoberturaTest(unittest.TestCase):
    def test_ticker_sem_cotacao_nunca_e_faltante(self):
        engine = _engine_com_auditoria()
        cobertura = auditar_cobertura_snapshots(
            DIA, session_factory=lambda: Session(engine))
        # VALE3 tem cotação (10/12) mas não tem snapshot no dia: falta.
        self.assertEqual(cobertura["faltantes"],
                         {"acoes": ["VALE3"], "fiis": []})
        # BSLI3/RZTR11 nunca tiveram cotação: listados à parte, não faltam.
        self.assertEqual(cobertura["sem_cotacao"],
                         {"acoes": ["BSLI3"], "fiis": ["RZTR11"]})
        self.assertEqual(cobertura["esperados"], {"acoes": 2, "fiis": 1})
        self.assertEqual(cobertura["gravados"], {"acoes": 1, "fiis": 1})
        self.assertFalse(cobertura["completa"])
        # VALE3 só tem cotação de 10/12: na data auditada ela está
        # aguardando a importação das 02:00, não é falha da coleta.
        self.assertEqual(cobertura["faltantes_sem_cotacao_na_data"],
                         {"acoes": ["VALE3"], "fiis": []})

    def test_completa_quando_so_faltam_os_sem_cotacao(self):
        engine = _engine_com_auditoria()
        with Session(engine) as sessao:
            ids = {ticker: ativo_id for ativo_id, ticker in sessao.execute(
                select(Ativo.id, Ativo.ticker)).all()}
            sessao.add(SnapshotAcao(
                ativo_id=ids["VALE3"], data_referencia=DIA,
                data_coleta=datetime(2026, 12, 11, 20, 0), preco=70.10))
            sessao.commit()
        cobertura = auditar_cobertura_snapshots(
            DIA, session_factory=lambda: Session(engine))
        self.assertTrue(cobertura["completa"])
        self.assertEqual(cobertura["faltantes"], {"acoes": [], "fiis": []})
        self.assertEqual(cobertura["sem_cotacao"],
                         {"acoes": ["BSLI3"], "fiis": ["RZTR11"]})
        self.assertEqual(cobertura["esperados"], {"acoes": 2, "fiis": 1})
        self.assertEqual(cobertura["gravados"], {"acoes": 2, "fiis": 1})


if __name__ == "__main__":
    unittest.main()

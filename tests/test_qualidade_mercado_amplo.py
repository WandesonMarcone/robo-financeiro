import json
import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import Session

from services.qualidade_mercado_amplo import (
    _numero_para_auditoria,
    filtrar_por_oportunidade,
)


def _engine_sqlite():
    """SQLite com NOW() registrado: o registrar usa NOW() no
    ON CONFLICT (função do Postgres)."""
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _registrar_now(dbapi_conn, _rec):
        dbapi_conn.create_function(
            "NOW", 0, lambda: datetime.now().isoformat(sep=" ")
        )

    return engine


class QualidadeMercadoAmploTest(unittest.TestCase):
    def test_mesma_triagem_por_classe_e_sem_dados_nao_aprova(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
            conn.exec_driver_sql("INSERT INTO oportunidades_triagem VALUES ('BOAA3','ACAO','TRIAGEM_MERCADO','2026-12-03','2026-12-03',1),('RUIM3','ACAO','TRIAGEM_MERCADO','2026-12-03','2026-12-03',0),('VELH3','ACAO','TRIAGEM_MERCADO','2026-11-01','2026-11-01',1)")
            conn.exec_driver_sql("INSERT INTO ativos VALUES (1,'BOOM11'),(2,'RUIM11'),(3,'VAZIO11')")
            conn.exec_driver_sql("INSERT INTO snapshots_fiis VALUES (1,1,'2026-12-03',0.95,0.12,10000000),(2,2,'2026-12-03',1.8,0.12,10000000),(3,3,'2026-12-03',NULL,NULL,NULL)")
        eventos = [{"ticker": t, "classe": "FII" if t.endswith("11") else "ACAO"}
                   for t in ("BOAA3", "RUIM3", "VELH3", "NOVO3", "BOOM11", "RUIM11", "VAZIO11")]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["BOAA3", "BOOM11"])
        self.assertEqual(contagem, {"aprovados": 2, "reprovados": 2, "sem_dados": 3})

    def test_fii_fora_do_catalogo_usa_uma_tabela_de_fundamentus(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "NOVO11", "classe": "FII"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={
            "NOVO11": {"pvp": 0.95, "dy": 0.12, "liquidez": 8000000, "vacancia": 0.04}
        }) as busca:
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["NOVO11"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})
        busca.assert_called_once_with({"NOVO11"})

    def test_acao_fora_da_triagem_usa_fundamentos_em_lote(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "NOVA3", "classe": "ACAO"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_acao_fundamentus", return_value={
            "NOVA3": {"pl": 8, "pvp": 1.1, "dy": 0.08, "roe": 0.14, "liquidez": 9000000}
        }) as busca, patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["NOVA3"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})
        busca.assert_called_once_with({"NOVA3"})

    def test_etf_bdr_aprovados_so_pelo_movimento_sem_fundamentus(self):
        """Radar unificado: ETF/BDR não têm fundamentos; o movimento acima
        do limite já é o sinal. Nenhuma consulta ao Fundamentus de FII."""
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "IVVB11", "classe": "ETF", "variacao": -6.0},
                   {"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}) as busca_fii:
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["IVVB11", "AAPL34"])
        self.assertEqual(contagem, {"aprovados": 2, "reprovados": 0, "sem_dados": 0})
        busca_fii.assert_called_once_with(set())
        self.assertEqual(aprovados[0]["indicadores"], {"variacao": -6.0})
        self.assertEqual(aprovados[0]["criterios_aprovados"], ["movimento"])

    def test_etf_bdr_registra_auditoria_com_motivo_movimento(self):
        """A auditoria do BDR registra motivo 'movimento', não fundamentos."""
        engine = _engine_sqlite()
        guardadas = {}

        @event.listens_for(engine, "before_execute")
        def _ouvir(_conn, clauseelement, _multiparams, params, _opts):
            if "INSERT INTO oportunidades_triagem" in str(clauseelement) and isinstance(params, dict):
                guardadas.update(params)

        meta = MetaData()
        Table("oportunidades_triagem", meta,
              Column("ticker", String), Column("classe", String),
              Column("fonte", String), Column("referencia_em", Date),
              Column("criado_em", DateTime), Column("elegivel", Boolean),
              Column("score", Integer), Column("motivos", Text),
              Column("criterios", Text),
              UniqueConstraint("ticker", "classe", "referencia_em", "fonte"))
        Table("ativos", meta, Column("id", Integer), Column("ticker", String))
        Table("snapshots_fiis", meta,
              Column("id", Integer), Column("ativo_id", Integer),
              Column("data_referencia", Date), Column("pvp", Numeric),
              Column("dy", Numeric), Column("liquidez", Numeric))
        meta.create_all(engine)
        eventos = [{"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
                sessao.commit()
        self.assertEqual([item["ticker"] for item in aprovados], ["AAPL34"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})
        self.assertEqual(guardadas["classe"], "BDR")
        self.assertTrue(guardadas["elegivel"])
        motivos = json.loads(guardadas["motivos"])
        criterios = json.loads(guardadas["criterios"])
        self.assertEqual(motivos, [{"criterio": "movimento", "resultado": "APROVADO", "valor": 5.0}])
        self.assertEqual(criterios, {"variacao": 5.0})

    def test_numero_para_auditoria(self):
        self.assertEqual(_numero_para_auditoria(Decimal("0.95")), 0.95)
        self.assertIsInstance(_numero_para_auditoria(Decimal("0.95")), float)
        self.assertEqual(_numero_para_auditoria(18), 18.0)
        self.assertIsNone(_numero_para_auditoria(None))
        self.assertIsNone(_numero_para_auditoria(float("nan")))
        self.assertEqual(_numero_para_auditoria("Logística"), "Logística")

    def test_fii_com_decimal_no_snapshot_registra_sem_erro(self):
        """Regressão 05/12/2026 (run 47527976170): o Neon devolve as
        colunas numeric do snapshot como Decimal; o json.dumps dos motivos
        na auditoria levantava TypeError e derrubava o ranking diário.

        A tabela de triagem aqui é COMPLETA (com criterios/motivos/score),
        então o registrar realmente executa — nos testes antigos ela era
        parcial e o registrar retornava False antes de serializar.
        O CAST(... AS jsonb) do SQLite converte o JSON ligado para 0 ao
        ler de volta (artefato só do SQLite); por isso o conteúdo é
        verificado nos parâmetros ligados ao INSERT, capturados aqui.
        """
        engine = _engine_sqlite()
        guardadas = {}

        @event.listens_for(engine, "before_execute")
        def _ouvir(_conn, clauseelement, _multiparams, params, _opts):
            if "INSERT INTO oportunidades_triagem" in str(clauseelement) and isinstance(params, dict):
                guardadas.update(params)

        meta = MetaData()
        Table("oportunidades_triagem", meta,
              Column("ticker", String), Column("classe", String),
              Column("fonte", String), Column("referencia_em", Date),
              Column("criado_em", DateTime), Column("elegivel", Boolean),
              Column("score", Integer), Column("motivos", Text),
              Column("criterios", Text),
              UniqueConstraint("ticker", "classe", "referencia_em", "fonte"))
        Table("ativos", meta, Column("id", Integer), Column("ticker", String))
        Table("snapshots_fiis", meta,
              Column("id", Integer), Column("ativo_id", Integer),
              Column("data_referencia", Date), Column("pvp", Numeric),
              Column("dy", Numeric), Column("liquidez", Numeric))
        meta.create_all(engine)
        ativos = meta.tables["ativos"]
        snaps = meta.tables["snapshots_fiis"]
        with Session(engine) as sessao:
            sessao.execute(ativos.insert().values(id=1, ticker="BOOM11"))
            sessao.execute(snaps.insert().values(
                id=1, ativo_id=1, data_referencia=date(2026, 12, 3),
                pvp=Decimal("0.95"), dy=Decimal("0.12"),
                liquidez=Decimal("10000000")))
            sessao.commit()
        eventos = [{"ticker": "BOOM11", "classe": "FII"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
                sessao.commit()
                linha = sessao.execute(text(
                    "SELECT ticker, score FROM oportunidades_triagem"
                    " WHERE ticker='BOOM11'"
                )).first()
        self.assertEqual([item["ticker"] for item in aprovados], ["BOOM11"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})
        self.assertIsNotNone(linha, "a auditoria deve ter sido gravada")
        motivos = json.loads(guardadas["motivos"])
        criterios = json.loads(guardadas["criterios"])
        self.assertEqual(criterios["pvp"], 0.95)
        self.assertEqual(criterios["dy"], 0.12)
        self.assertTrue(all(
            isinstance(m.get("valor"), (int, float)) or m.get("valor") is None
            for m in motivos
        ))


if __name__ == "__main__":
    unittest.main()

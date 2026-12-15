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

    def test_etf_bdr_sem_consulta_de_volume_nao_aprovados(self):
        """Radar unificado: ETF/BDR não têm fundamentos, mas liquidez e
        preço são critérios obrigatórios. Nenhuma consulta ao Fundamentus
        de FII.

        Sem a tabela de EOD, a consulta de volume falha: critério
        obrigatório não verificado NÃO aprova só pelo movimento — o ativo
        fica fora do alerta e conta como sem_dados (não verificado). Com
        volume disponível, vale o piso (ver os testes de volume abaixo).
        """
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
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 0, "sem_dados": 2})
        busca_fii.assert_called_once_with(set())
        self.assertEqual(eventos[0]["indicadores"],
                         {"variacao": -6.0, "volume_medio": None, "preco": 0.0})
        self.assertEqual(eventos[0]["criterios_aprovados"], ["movimento"])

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
        eod = Table("mercado_cotacoes_eod", meta,
                    Column("data_referencia", Date), Column("classe", String),
                    Column("ticker", String), Column("fechamento", Numeric),
                    Column("variacao_dia", Numeric),
                    Column("volume_financeiro_estimado", Numeric),
                    Column("fonte", String))
        meta.create_all(engine)
        with Session(engine) as sessao:
            for dia in (date(2026, 11, 27), date(2026, 11, 30),
                        date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)):
                sessao.execute(eod.insert().values(
                    data_referencia=dia, classe="BDR", ticker="AAPL34",
                    fechamento=50, variacao_dia=5,
                    volume_financeiro_estimado=25_000_000, fonte="BRAPI_LIST"))
            sessao.commit()
        eventos = [{"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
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
        self.assertEqual(motivos, [
            {"criterio": "movimento", "resultado": "APROVADO", "valor": 5.0},
            {"criterio": "volume", "resultado": "APROVADO", "valor": 25000000.0},
            {"criterio": "preco", "resultado": "APROVADO", "valor": 50.0},
        ])
        self.assertEqual(criterios, {"variacao": 5.0,
                                     "volume_medio": 25000000.0, "preco": 50.0})

    def _motor_com_eod(self, linhas_eod, triagem=(), ativos=(), snapshots=()):
        """Motor SQLite com as tabelas mínimas + mercado_cotacoes_eod.

        linhas_eod: lista de (ticker, classe, data, volume).
        triagem: lista de (ticker, elegivel, referencia_em).
        ativos: lista de (id, ticker).
        snapshots: lista de (id, ativo_id, data_referencia, pvp, dy, liquidez).
        """
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
            conn.exec_driver_sql("CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT, ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, fonte TEXT)")
        with Session(engine) as sessao:
            for ticker, elegivel, referencia_em in triagem:
                sessao.execute(text(
                    "INSERT INTO oportunidades_triagem "
                    "(ticker, classe, fonte, referencia_em, criado_em, elegivel) "
                    "VALUES (:ticker, 'ACAO', 'TRIAGEM_MERCADO', :ref, :ref, :elegivel)"),
                    {"ticker": ticker, "ref": referencia_em, "elegivel": elegivel})
            for id_, ticker in ativos:
                sessao.execute(text("INSERT INTO ativos (id, ticker) VALUES (:id, :ticker)"),
                               {"id": id_, "ticker": ticker})
            for id_, ativo_id, data_ref, pvp, dy, liquidez in snapshots:
                # O SQLite não liga Decimal em SQL cru: converte para float
                # (a coluna é NUMERIC e o valor é só dado de teste).
                sessao.execute(text(
                    "INSERT INTO snapshots_fiis "
                    "(id, ativo_id, data_referencia, pvp, dy, liquidez) "
                    "VALUES (:id, :ativo_id, :data, :pvp, :dy, :liquidez)"),
                    {"id": id_, "ativo_id": ativo_id, "data": data_ref,
                     "pvp": float(pvp), "dy": float(dy), "liquidez": float(liquidez)})
            for ticker, classe, dia, volume in linhas_eod:
                sessao.execute(text(
                    "INSERT INTO mercado_cotacoes_eod "
                    "(data_referencia, classe, ticker, fechamento, variacao_dia, "
                    "volume_financeiro_estimado, fonte) "
                    "VALUES (:dia, :classe, :ticker, 50, 5, :volume, 'BRAPI_LIST')"),
                    {"dia": dia, "classe": classe, "ticker": ticker, "volume": volume})
            sessao.commit()
        return engine

    def _dias_eod(self):
        return [date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1),
                date(2026, 12, 2), date(2026, 12, 3)]

    def test_etf_abaixo_do_piso_de_volume_nao_aprovado(self):
        """ETF com volume médio < R$ 10M não entra no Mercado em Foco."""
        linhas = [("PEQU11", "ETF", dia, 5_000_000) for dia in self._dias_eod()]
        engine = self._motor_com_eod(linhas)
        eventos = [{"ticker": "PEQU11", "classe": "ETF", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 1, "sem_dados": 0})

    def test_bdr_abaixo_do_piso_de_volume_nao_aprovado(self):
        """BDR com volume médio < R$ 20M não entra no Mercado em Foco."""
        linhas = [("PEQU34", "BDR", dia, 10_000_000) for dia in self._dias_eod()]
        engine = self._motor_com_eod(linhas)
        eventos = [{"ticker": "PEQU34", "classe": "BDR", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 1, "sem_dados": 0})

    def test_etf_bdr_acima_dos_pisos_aprovados(self):
        """ETF >= R$ 10M e BDR >= R$ 20M de volume médio são aprovados."""
        dias = self._dias_eod()
        linhas = ([("GRAN11", "ETF", dia, 15_000_000) for dia in dias]
                 + [("GRAN34", "BDR", dia, 25_000_000) for dia in dias])
        engine = self._motor_com_eod(linhas)
        eventos = [{"ticker": "GRAN11", "classe": "ETF", "variacao": 5.0,
                    "preco_atual": Decimal("50")},
                   {"ticker": "GRAN34", "classe": "BDR", "variacao": -5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["GRAN11", "GRAN34"])
        self.assertEqual(contagem, {"aprovados": 2, "reprovados": 0, "sem_dados": 0})
        self.assertEqual(aprovados[0]["criterios_aprovados"],
                         ["movimento", "volume", "preco"])

    def test_acao_fii_nao_mudam_com_filtro_de_volume(self):
        """O filtro de volume só vale para ETF/BDR: ação e FII aprovados
        pela triagem seguem aprovados, e o ETF sem volume segue fora."""
        linhas = [("PEQU11", "ETF", dia, 5_000_000) for dia in self._dias_eod()]
        engine = self._motor_com_eod(
            linhas,
            triagem=[("BOAA3", 1, date(2026, 12, 3))],
            ativos=[(1, "BOOM11")],
            snapshots=[(1, 1, date(2026, 12, 3), Decimal("0.95"),
                        Decimal("0.12"), Decimal("10000000"))])
        eventos = [{"ticker": "BOAA3", "classe": "ACAO"},
                   {"ticker": "BOOM11", "classe": "FII"},
                   {"ticker": "PEQU11", "classe": "ETF", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["BOAA3", "BOOM11"])
        self.assertEqual(contagem, {"aprovados": 2, "reprovados": 1, "sem_dados": 0})

    def test_falha_na_consulta_de_volume_nao_aprova_etf_bdr(self):
        """Falha fechado: se a consulta de volume falhar, ETF/BDR NÃO são
        aprovados só pelo movimento. Liquidez não verificada = fora do
        alerta, contado como sem_dados; o preço (conhecido) continua
        avaliado por critério próprio."""
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "IVVB11", "classe": "ETF", "variacao": -6.0,
                    "preco_atual": Decimal("80")},
                   {"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}), \
             patch("services.qualidade_mercado_amplo._medias_volume_recente",
                   side_effect=RuntimeError("banco fora")):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 0, "sem_dados": 2})
        # Movimento e preço passaram nos seus critérios; volume ficou
        # SEM_DADO e por isso não entra nos aprovados nem libera o alerta.
        self.assertEqual(eventos[0]["criterios_aprovados"], ["movimento", "preco"])
        self.assertIsNone(eventos[0]["indicadores"]["volume_medio"])

    def test_filtro_usa_media_de_5_pregoes_e_nao_o_volume_do_dia(self):
        """A média de 5 pregões decide: ETF com dia fraco mas média alta passa."""
        dias = self._dias_eod()
        volumes = [30_000_000, 30_000_000, 30_000_000, 30_000_000, 1_000_000]
        linhas = [("MEDI11", "ETF", dia, vol) for dia, vol in zip(dias, volumes)]
        engine = self._motor_com_eod(linhas)
        eventos = [{"ticker": "MEDI11", "classe": "ETF", "variacao": 5.0,
                    "preco_atual": Decimal("50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["MEDI11"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})

    def test_etf_com_preco_abaixo_de_1_real_nao_aprovado(self):
        """Volume acima do piso não salva ETF com preço abaixo de R$ 1,00."""
        linhas = [("BARA11", "ETF", dia, 15_000_000) for dia in self._dias_eod()]
        engine = self._motor_com_eod(linhas)
        eventos = [{"ticker": "BARA11", "classe": "ETF", "variacao": 5.0,
                    "preco_atual": Decimal("0.50")}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 1, "sem_dados": 0})

    def test_fii_fundamentus_marca_cada_indicador_pelo_seu_criterio(self):
        """Indicador apenas preenchido (imóveis, segmento) não é critério
        aprovado: a marcação é por indicador, não pelo resultado geral.
        Vacância tem critério próprio (<= vacancia_max) no fallback."""
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "NOVO11", "classe": "FII"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={
            "NOVO11": {"pvp": 0.95, "dy": 0.12, "liquidez": 8000000,
                       "vacancia": 0.04, "inadimplencia": None,
                       "imoveis": 12, "segmento": "Logística"}
        }):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual([item["ticker"] for item in aprovados], ["NOVO11"])
        self.assertEqual(contagem, {"aprovados": 1, "reprovados": 0, "sem_dados": 0})
        self.assertEqual(aprovados[0]["criterios_aprovados"],
                         ["pvp", "dy", "liquidez", "vacancia"])

    def test_fii_reprovado_no_geral_mantem_indicadores_que_passaram(self):
        """Um indicador fora do critério reprova o ativo, mas não apaga os
        que passaram: dy baixo reprova, pvp/liquidez/vacância seguem
        marcados como aprovados nos seus critérios (auditoria honesta)."""
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE oportunidades_triagem (ticker TEXT, classe TEXT, fonte TEXT, referencia_em DATE, criado_em DATETIME, elegivel BOOLEAN)")
            conn.exec_driver_sql("CREATE TABLE ativos (id INTEGER, ticker TEXT)")
            conn.exec_driver_sql("CREATE TABLE snapshots_fiis (id INTEGER, ativo_id INTEGER, data_referencia DATE, pvp NUMERIC, dy NUMERIC, liquidez NUMERIC)")
        eventos = [{"ticker": "PARC11", "classe": "FII"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus", return_value={
            "PARC11": {"pvp": 0.95, "dy": 0.05, "liquidez": 8000000,
                       "vacancia": 0.04, "inadimplencia": None,
                       "imoveis": 12, "segmento": "Logística"}
        }):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 1, "sem_dados": 0})
        self.assertEqual(eventos[0]["criterios_aprovados"],
                         ["pvp", "liquidez", "vacancia"])

    def test_fii_snapshot_local_marca_cada_indicador_pelo_seu_criterio(self):
        """No snapshot local, pvp fora da faixa reprova o ativo, mas dy e
        liquidez que passaram continuam aprovados nos seus critérios."""
        engine = self._motor_com_eod(
            [], ativos=[(1, "RUIM11")],
            snapshots=[(1, 1, date(2026, 12, 3), Decimal("1.8"),
                        Decimal("0.12"), Decimal("10000000"))])
        eventos = [{"ticker": "RUIM11", "classe": "FII"}]
        with patch("services.qualidade_mercado_amplo._buscar_indicadores_fii_fundamentus",
                   return_value={}):
            with Session(engine) as sessao:
                aprovados, contagem = filtrar_por_oportunidade(sessao, eventos, date(2026, 12, 3))
        self.assertEqual(aprovados, [])
        self.assertEqual(contagem, {"aprovados": 0, "reprovados": 1, "sem_dados": 0})
        self.assertEqual(eventos[0]["criterios_aprovados"], ["dy", "liquidez"])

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

import unittest
from datetime import date
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from services.qualidade_mercado_amplo import filtrar_por_oportunidade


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


if __name__ == "__main__":
    unittest.main()

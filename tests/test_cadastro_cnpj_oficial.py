import unittest
import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from services.cadastro_cnpj_oficial import (
    cnpj_valido, extrair_cadastro, combinar_mapas_oficiais,
    preencher_cnpj_ativos,
)

class TestCadastroCNPJ(unittest.TestCase):
    def test_digitos(self):
        self.assertEqual(cnpj_valido("33.000.167/0001-01"),"33000167000101")
        self.assertEqual(cnpj_valido("05.878.397/0001-32"),"05878397000132")
        self.assertIsNone(cnpj_valido("31.628.739/0001-04"))
        self.assertIsNone(cnpj_valido("00000000000000"))

    def test_multiplas_classes_e_ambiguos(self):
        geral=pd.DataFrame([{"CNPJ_Companhia":c,"Nome_Empresarial":n} for c,n in [("33.000.167/0001-01","Petrobras"),("05.878.397/0001-32","Allos")]])
        valores=pd.DataFrame([{"CNPJ_Companhia":c,"Codigo_Negociacao":t,"Valor_Mobiliario":"Ações Ordinárias","Mercado":"Bolsa","Data_Fim_Negociacao":fim} for c,t,fim in [
            ("33.000.167/0001-01","PETR3",""),("33.000.167/0001-01","PETR4",""),
            ("05.878.397/0001-32","ALOS3",""),("05.878.397/0001-32","ANTG3","2020-01-01"),
            ("33.000.167/0001-01","AMBG3",""),("05.878.397/0001-32","AMBG3","")]])
        mapa, ambiguos=extrair_cadastro(geral,valores)
        self.assertEqual(mapa["PETR3"]["cnpj"],mapa["PETR4"]["cnpj"])
        self.assertNotIn("ANTG3",mapa)
        self.assertEqual(ambiguos,["AMBG3"])

    def test_layout_real_prioriza_valor_mobiliario(self):
        geral=pd.DataFrame([{"CNPJ_Companhia":"33.000.167/0001-01","Nome_Empresarial":"Petrobras"}])
        valores=pd.DataFrame([{"CNPJ_Companhia":"33.000.167/0001-01","Codigo_Negociacao":"PETR4","Valor_Mobiliario":"Ações Preferenciais","Tipo":"Outro","Mercado":"Bolsa","Data_Fim_Negociacao":float("nan")}])
        mapa,_=extrair_cadastro(geral,valores)
        self.assertEqual(mapa["PETR4"]["cnpj"],"33000167000101")

    def test_historico_oficial_preenche_ausencia_sem_substituir_atual(self):
        atual = {"PETR4": {"cnpj": "33000167000101"}}
        anterior = {
            "PETR4": {"cnpj": "00000000000000"},
            "AZZA3": {"cnpj": "12345678000199"},
        }
        mapa, referencias, ambiguos = combinar_mapas_oficiais([
            (2026, atual, set(), "fca-2026"),
            (2025, anterior, set(), "fca-2025"),
        ])
        self.assertEqual(mapa["PETR4"]["cnpj"], "33000167000101")
        self.assertEqual(mapa["AZZA3"]["cnpj"], "12345678000199")
        self.assertEqual(referencias["AZZA3"]["ano"], 2025)
        self.assertFalse(ambiguos)

    def test_ambiguidade_nunca_usa_historico_como_chute(self):
        mapa, referencias, _ = combinar_mapas_oficiais([
            (2026, {}, {"TEST3"}, "fca-2026"),
            (2025, {"TEST3": {"cnpj": "12345678000199"}}, set(), "fca-2025"),
        ])
        self.assertNotIn("TEST3", mapa)
        self.assertNotIn("TEST3", referencias)


def _engine_com_ativos_e_cadastro():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker TEXT UNIQUE,"
            " cnpj TEXT UNIQUE, tipo TEXT)")
    return engine


class TestPreencherCnpjAtivos(unittest.TestCase):
    def test_preenche_nulos_quando_cadastro_tem_o_cnpj(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('PETR3', NULL, 'ACAO'), ('VALE3', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "VALE3": "33592510000154"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
        self.assertEqual(atualizados, ["PETR3", "VALE3"])
        self.assertEqual(linhas["PETR3"], "33000167000101")
        self.assertEqual(linhas["VALE3"], "33592510000154")

    def test_so_um_ticker_por_cnpj_on_pn_e_segunda_passada_nao_muda_nada(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('PETR3', NULL, 'ACAO'), ('PETR4', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "PETR4": "33000167000101"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
            segunda = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "PETR4": "33000167000101"})
        # Só o primeiro em ordem alfabética recebe o CNPJ; o outro fica NULL.
        self.assertEqual(atualizados, ["PETR3"])
        self.assertEqual(linhas["PETR3"], "33000167000101")
        self.assertIsNone(linhas["PETR4"])
        self.assertEqual(segunda, [])

    def test_marcador_pendente_e_substituido_quando_o_cnpj_esta_livre(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('KNCR11', 'PENDENTE-KNCR11', 'FII')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "KNCR11": "16706958000132"})
            cnpj = sessao.execute(
                text("SELECT cnpj FROM ativos WHERE ticker='KNCR11'")).scalar()
        self.assertEqual(atualizados, ["KNCR11"])
        self.assertEqual(cnpj, "16706958000132")

    def test_nao_toca_cnpj_real_nem_marcador_cujo_cnpj_ja_tem_dono(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('RENT3', '16670085000155', 'ACAO'),"
                " ('RENT4', 'PENDENTE-RENT4', 'ACAO'),"
                " ('DIVER3', '11111111000111', 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "RENT4": "16670085000155", "DIVER3": "22222222000122"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
        # RENT4 fica com o marcador de propósito (RENT3 já guarda o CNPJ
        # da Localiza, decisão da 0020) e DIVER3 mantém o CNPJ real.
        self.assertEqual(atualizados, [])
        self.assertEqual(linhas["RENT4"], "PENDENTE-RENT4")
        self.assertEqual(linhas["DIVER3"], "11111111000111")

    def test_cnpj_invalido_ou_ausente_e_ignorado(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('TEST3', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "TEST3": "123", "FALTA3": "33000167000101"})
            cnpj = sessao.execute(
                text("SELECT cnpj FROM ativos WHERE ticker='TEST3'")).scalar()
        self.assertEqual(atualizados, [])
        self.assertIsNone(cnpj)

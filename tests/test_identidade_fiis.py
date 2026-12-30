import unittest
from datetime import date
from types import SimpleNamespace

from modules.identidade_fiis import (
    ativo_fii_por_cnpj, identidade_fii_verificada, ticker_vigente_fii,
    tickers_fiis_vigentes,
)
from scripts.auditar_cobertura_noturna import avaliar_linhas


REFERENCIA = date(2026, 12, 30)


class IdentidadeFiiTests(unittest.TestCase):
    def test_alias_oficial_tem_data_de_vigencia_e_cnpj(self):
        self.assertEqual(ticker_vigente_fii("CVBI11", date(2025, 9, 23)), "CVBI11")
        self.assertEqual(ticker_vigente_fii("CVBI11", date(2025, 9, 24)), "PCIP11")
        self.assertEqual(ticker_vigente_fii("HSRE11", date(2026, 7, 26)), "HSRE11")
        self.assertEqual(ticker_vigente_fii("HSRE11", date(2026, 7, 27)), "BTRU11")
        self.assertEqual(ticker_vigente_fii("BTRU11", date(2026, 7, 26)), "HSRE11")
        self.assertEqual(ticker_vigente_fii("PCIP11", date(2025, 9, 23)), "CVBI11")
        self.assertEqual(identidade_fii_verificada("PCIP11")[2], "28729197000113")
        self.assertEqual(identidade_fii_verificada("BTRU11")[2], "08098114000128")
        self.assertIsNone(identidade_fii_verificada("MXRF11"))
        self.assertEqual(tickers_fiis_vigentes(
            ["CVBI11", "HSRE11", "BTRU11", "MXRF11"], REFERENCIA),
            ["PCIP11", "BTRU11", "MXRF11"])

    def test_auditoria_nao_esconde_sucessor_ausente_nem_dobra_alias(self):
        linhas = [["Ticker"], ["CVBI11", "OK 30/12 01:00"],
                  ["HSRE11", "OK 25/12 00:10"], ["BTRU11", "OK 30/12 00:10"],
                  ["MXRF11", "OK 30/12 00:10"]]
        resultado = avaliar_linhas(linhas, coluna_carimbo=1, referencia=REFERENCIA,
                                   atraso_maximo_dias=1, fiis=True)
        self.assertEqual(resultado["total"], 3)
        self.assertEqual(resultado["atualizados"], 2)
        self.assertEqual(resultado["ausentes"], ["PCIP11"])
        self.assertEqual(resultado["atrasados"], [])
        linhas.append(["PCIP11", "OK 25/12 00:10"])
        resultado = avaliar_linhas(linhas, coluna_carimbo=1, referencia=REFERENCIA,
                                   atraso_maximo_dias=1, fiis=True)
        self.assertEqual(resultado["atrasados"], ["PCIP11"])
        linhas[-1][1] = "OK 30/12 00:10"
        resultado = avaliar_linhas(linhas, coluna_carimbo=1, referencia=REFERENCIA,
                                   atraso_maximo_dias=1, fiis=True)
        self.assertEqual(resultado["atualizados"], 3)
        self.assertEqual(resultado["aliases_historicos"], ["CVBI11", "HSRE11"])

    def test_auditoria_historica_exige_so_codigo_negociado_na_data(self):
        linhas = [["Ticker"], ["CVBI11", "OK 23/09 00:10"],
                  ["PCIP11", "OK 24/09 00:10"]]
        resultado = avaliar_linhas(linhas, coluna_carimbo=1, referencia=date(2025, 9, 23),
                                   atraso_maximo_dias=1, fiis=True)
        self.assertEqual(resultado["total"], 1)
        self.assertEqual(resultado["atualizados"], 1)

    def test_documentos_associam_codigo_negociado_sem_ambiguidade(self):
        antigo = SimpleNamespace(ticker="HSRE11")
        novo = SimpleNamespace(ticker="BTRU11")
        self.assertIs(ativo_fii_por_cnpj([antigo, novo], "08098114000128",
                                       date(2026, 7, 26)), antigo)
        self.assertIs(ativo_fii_por_cnpj([novo, antigo], "08098114000128",
                                       date(2026, 7, 27)), novo)
        outro = SimpleNamespace(ticker="OUTR11")
        self.assertIsNone(ativo_fii_por_cnpj([antigo, outro], "08098114000128"))
        self.assertIsNone(ativo_fii_por_cnpj([antigo, novo], "00000000000000"))

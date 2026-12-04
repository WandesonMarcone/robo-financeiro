import unittest
from datetime import date
from unittest.mock import patch
from services.alertas_movimento import calcular_alertas
from services.movimentos_mercado import variacao_percentual, classificar_movimento, chave_evento, destinatarios
from services.configuracoes_alertas import normalizar_configuracao


class MovimentoMercadoTest(unittest.TestCase):
    def setUp(self):
        self.config = normalizar_configuracao({})

    def test_limite_e_queda_pequena(self):
        self.assertIsNone(classificar_movimento("FII", "diario", "9.99", "10", self.config))
        self.assertEqual(classificar_movimento("FII", "diario", "9.70", "10", self.config)["direcao"], "queda")
        self.assertEqual(classificar_movimento("ACAO", "diario", "104", "100", self.config)["direcao"], "alta")

    def test_dados_invalidos_e_extraordinario(self):
        self.assertIsNone(variacao_percentual(10, 0))
        self.assertTrue(classificar_movimento("FII", "diario", 9.4, 10, self.config)["extraordinario"])
        self.config["ETF"]["enabled"] = False
        self.assertIsNone(classificar_movimento("ETF", "semanal", 80, 100, self.config))

    def test_chave_semana_e_destinatarios(self):
        self.assertEqual(chave_evento("mxrf11", "FII", "semanal", date(2026,12,3), "queda"),
                         chave_evento("MXRF11", "FII", "semanal", date(2026,12,4), "queda"))
        evento = {"ticker":"MXRF11", "extraordinario":False}
        usuarios = [{"chat_id":2,"alertas_ativos":True,"tickers":["MXRF11"]},
                    {"chat_id":3,"alertas_ativos":True,"tickers":["PETR4"]}]
        self.assertEqual(destinatarios(evento, usuarios, 1, self.config), ["1", "2"])
        evento["extraordinario"] = True
        self.assertEqual(destinatarios(evento, usuarios, 1, self.config), ["1", "2", "3"])

    def test_mercado_amplo_preserva_apenas_alertas_legados_etf_bdr(self):
        with patch('services.alertas_movimento.ler_movimentos', return_value=[]) as ler:
            self.assertEqual(calcular_alertas(None, self.config, 'diario',
                                             classes=('ETF', 'BDR')), [])
        self.assertEqual([call.args[1] for call in ler.call_args_list], ['ETF', 'BDR'])
        with self.assertRaisesRegex(ValueError, 'classes'):
            calcular_alertas(None, self.config, classes=('CRIPTO',))

if __name__ == "__main__": unittest.main()

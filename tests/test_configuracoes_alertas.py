import unittest

from services.configuracoes_alertas import normalizar_configuracao


class ConfiguracaoAlertasTest(unittest.TestCase):
    def test_aplica_padrao_por_classe(self):
        config = normalizar_configuracao({})
        self.assertEqual(config["ACAO"]["daily_down"], 4.0)
        self.assertEqual(config["FII"]["weekly"], 6.0)
        self.assertTrue(config["global"]["admin_all_market"])
        self.assertEqual(config["global"]["min_volume"], 100000.0)

    def test_normaliza_valores_e_preserva_desativacao(self):
        config = normalizar_configuracao({
            "ETF": {"daily_up": "2.5", "daily_down": 2, "weekly": 7, "enabled": False},
            "global": {"extraordinary_multiplier": 3, "weekly_top_n": 10},
        })
        self.assertEqual(config["ETF"]["daily_up"], 2.5)
        self.assertFalse(config["ETF"]["enabled"])
        self.assertEqual(config["global"]["weekly_top_n"], 10)

    def test_rejeita_limite_invalido(self):
        with self.assertRaises(ValueError):
            normalizar_configuracao({"BDR": {"weekly": 0}})
        with self.assertRaises(ValueError):
            normalizar_configuracao({"global": {"min_volume": -1}})


if __name__ == "__main__":
    unittest.main()

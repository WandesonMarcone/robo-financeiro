"""Os pisos de qualidade de ETF/BDR têm uma só fonte da verdade.

O importar das 02:00 (PR #165) e o Radar (PR #166) usavam cópias
independentes das mesmas constantes — mudar o valor num lugar e
esquecer o outro deixava os dois caminhos divergindo em silêncio.
Estes testes travam a dedup: os dois módulos precisam apontar para
os MESMOS objetos de ``services.limites_qualidade_mercado`` (não
basta terem o mesmo valor) e os valores precisam ser os decididos
pelo usuário (ETF R$ 10M, BDR R$ 20M, preço R$ 1,00, janela 5 dias).

Contra o código antigo (constantes duplicadas, uma cópia em cada
módulo) ``test_importar_e_radar_usam_os_mesmos_objetos`` falha: cada
módulo tem o seu próprio objeto, então ``assertIs`` não passa.
"""
import unittest

import scripts.mercado_amplo_eod as importar_mod
import services.limites_qualidade_mercado as limites
import services.qualidade_mercado_amplo as radar_mod

NOMES = (
    "VOLUME_MINIMO_ETF",
    "VOLUME_MINIMO_BDR",
    "PRECO_MINIMO_INSTRUMENTO",
    "JANELA_MEDIA_VOLUME_DIAS",
)


class LimitesQualidadeMercadoTest(unittest.TestCase):
    def test_valores_decididos_pelo_usuario(self):
        self.assertEqual(limites.VOLUME_MINIMO_ETF, 10_000_000)
        self.assertEqual(limites.VOLUME_MINIMO_BDR, 20_000_000)
        self.assertEqual(limites.PRECO_MINIMO_INSTRUMENTO, 1.0)
        self.assertEqual(limites.JANELA_MEDIA_VOLUME_DIAS, 5)

    def test_importar_e_radar_usam_os_mesmos_objetos(self):
        """Os dois caminhos importam da fonte única, não copiam valores."""
        for nome in NOMES:
            with self.subTest(nome=nome):
                self.assertIs(getattr(importar_mod, nome),
                              getattr(limites, nome))
                self.assertIs(getattr(radar_mod, nome),
                              getattr(limites, nome))

    def test_importar_e_radar_concordam_entre_si(self):
        for nome in NOMES:
            with self.subTest(nome=nome):
                self.assertEqual(getattr(importar_mod, nome),
                                 getattr(radar_mod, nome))


if __name__ == "__main__":
    unittest.main()

import unittest

from services.auditoria_completude_ativos import avaliar_completude


class AuditoriaCompletudeTest(unittest.TestCase):
    def test_fii_exige_numero_de_imoveis_e_evidencia(self):
        resultado = avaliar_completude(
            "FII",
            {"nome_fundo": "Fundo X", "numero_imoveis": 12, "segmentos": "Logistica"},
            {"segmentos": ["relatorio-gerencial-2026-11.pdf"]},
        )
        self.assertEqual("REVISAR", resultado["status"])
        self.assertIn("numero_imoveis", resultado["campos_pendentes"])
        self.assertNotIn("segmentos", resultado["campos_pendentes"])

    def test_fii_com_evidencia_dos_campos_sensiveis_continua_parcial_se_faltar_outros(self):
        resultado = avaliar_completude(
            "FII",
            {"nome_fundo": "Fundo X", "numero_imoveis": 12, "segmentos": "Logistica",
             "vacancia": 0.02, "inadimplencia": 0.0},
            {campo: ["relatorio-gerencial-2026-11.pdf"] for campo in
             ("numero_imoveis", "segmentos", "vacancia", "inadimplencia")},
        )
        self.assertEqual("PARCIAL", resultado["status"])
        self.assertIn("pvp", resultado["campos_pendentes"])

    def test_acao_sem_dados(self):
        self.assertEqual("SEM_DADOS", avaliar_completude("ACAO", {})["status"])


if __name__ == "__main__":
    unittest.main()

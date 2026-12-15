import unittest

from services.auditoria_completude_ativos import (
    avaliar_completude,
    campos_obrigatorios_fii,
    montar_dados_fii,
    normalizar_tipo_fundo,
)


def _base_papel_completa():
    dados = {
        "nome_fundo": "Fundo CRI X",
        "tipo_fundo": "Papel",
        "segmentos": "CRI",
        "pvp": 0.93,
        "dy": 0.1373,
        "liquidez": 23_864_800,
        "patrimonio_liquido": 1_000_000_000,
        "alavancagem": 12.5,
        "inadimplencia": 0.0,
        "data_referencia": "2026-12-14",
    }
    evidencias = {
        "segmentos": ["evidencias_taxonomia_ativos fonte CATALOGO"],
        "alavancagem": ["gerencial: alavancagem de 12,5%"],
        "inadimplencia": ["gerencial: inadimplencia zero"],
    }
    return dados, evidencias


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

    def test_papel_nao_cobra_walt_inquilinos_vacancia_mas_cobra_alavancagem(self):
        aplicaveis, nao_aplicaveis = campos_obrigatorios_fii("Papel")
        for campo in ("walt", "inquilinos", "vacancia", "numero_imoveis",
                      "concentracao_locatarios"):
            self.assertIn(campo, nao_aplicaveis)
            self.assertNotIn(campo, aplicaveis)
        self.assertIn("alavancagem", aplicaveis)
        self.assertIn("inadimplencia", aplicaveis)

    def test_papel_completo_sem_campos_imobiliarios(self):
        dados, evidencias = _base_papel_completa()
        resultado = avaliar_completude("FII", dados, evidencias)
        self.assertEqual("COMPLETO", resultado["status"])
        self.assertEqual(100.0, resultado["cobertura"])
        self.assertEqual([], resultado["campos_pendentes"])
        motivos = {item["campo"]: item["motivo"]
                   for item in resultado["campos_nao_aplicaveis"]}
        self.assertEqual("N/A — fundo de papel", motivos["vacancia"])

    def test_papel_sem_alavancagem_nao_e_completo(self):
        dados, evidencias = _base_papel_completa()
        del dados["alavancagem"]
        resultado = avaliar_completude("FII", dados, evidencias)
        self.assertEqual("PARCIAL", resultado["status"])
        self.assertIn("alavancagem", resultado["campos_pendentes"])

    def test_marcador_na_nao_conta_como_dado(self):
        dados, evidencias = _base_papel_completa()
        dados["alavancagem"] = "N/A — fundo de papel"
        resultado = avaliar_completude("FII", dados, evidencias)
        self.assertIn("alavancagem", resultado["campos_pendentes"])

    def test_fof_nao_cobra_imobiliario_nem_inadimplencia(self):
        aplicaveis, nao_aplicaveis = campos_obrigatorios_fii("FOF")
        self.assertIn("inadimplencia", nao_aplicaveis)
        self.assertIn("vacancia", nao_aplicaveis)
        self.assertIn("alavancagem", aplicaveis)

    def test_tipo_desconhecido_cobra_tudo_e_tipo_fica_pendente(self):
        resultado = avaliar_completude("FII", {"nome_fundo": "Fundo X"})
        self.assertIsNone(resultado["tipo_fundo"])
        self.assertEqual([], resultado["campos_nao_aplicaveis"])
        for campo in ("tipo_fundo", "vacancia", "walt", "inquilinos",
                      "alavancagem", "pvp", "dy", "liquidez"):
            self.assertIn(campo, resultado["campos_pendentes"])

    def test_segmentos_vazio_nao_e_preenchido(self):
        resultado = avaliar_completude(
            "FII", {"nome_fundo": "Fundo X", "segmentos": []})
        self.assertIn("segmentos", resultado["campos_pendentes"])
        self.assertNotIn("segmentos", resultado["campos_preenchidos"])

    def test_evidencia_com_alias_da_extracao_conta(self):
        resultado = avaliar_completude(
            "FII",
            {"nome_fundo": "Fundo X", "tipo_fundo": "Tijolo",
             "vacancia_fisica_pct": 3.2, "qtd_imoveis": 10,
             "alavancagem_pct": 5.0, "walt_anos": 4.5},
            {"vacancia_fisica_pct": ["gerencial: vacancia fisica 3,2%"],
             "qtd_imoveis": ["gerencial: 10 imoveis"],
             "alavancagem_pct": ["gerencial: alavancagem 5%"],
             "walt_anos": ["gerencial: WALT 4,5 anos"]},
        )
        self.assertEqual([], resultado["campos_sem_evidencia"])
        for campo in ("vacancia", "numero_imoveis", "alavancagem", "walt"):
            self.assertNotIn(campo, resultado["campos_pendentes"])

    def test_campo_sensivel_sem_evidencia_nao_entra_na_cobertura(self):
        dados, evidencias = _base_papel_completa()
        del evidencias["alavancagem"]
        resultado = avaliar_completude("FII", dados, evidencias)
        self.assertEqual("REVISAR", resultado["status"])
        self.assertEqual(["alavancagem"], resultado["campos_sem_evidencia"])
        self.assertLess(resultado["cobertura"], 100.0)

    def test_normalizar_tipo_fundo(self):
        self.assertEqual("Papel", normalizar_tipo_fundo("papel/cri"))
        self.assertEqual("Papel", normalizar_tipo_fundo(["CRI", "Papel"]))
        self.assertIsNone(normalizar_tipo_fundo(["CRI", "Logística"]))
        self.assertIsNone(normalizar_tipo_fundo("Logística"))
        self.assertEqual("Híbrido", normalizar_tipo_fundo("Hibrido"))
        self.assertEqual("FOF", normalizar_tipo_fundo("cotas de fiis"))


class MontarDadosFiiTest(unittest.TestCase):
    def _fontes_papel(self):
        return {
            "catalogo": {"nome_emissor": "FUNDO CRI X", "setor": "CRI"},
            "taxonomia": {"classe": "Papel", "segmento": "CRI",
                          "fonte": "CATALOGO_FII_VERIFICADO"},
            "conflitos_tipo": ["Papel"],
            "snapshot": {"data_referencia": "2026-12-14", "fonte": "Google Sheets",
                         "pvp": 0.93, "dy": 0.1373, "liquidez": 1000,
                         "qtd_imoveis": 0, "walt": None, "alavancagem": None},
            "financeiro": {"data_referencia": "2026-11-01", "fonte": "CVM",
                           "patrimonio_liquido": 123.0,
                           "vacancia_fisica": None},
            "extracao_gerencial": {
                "segmentos": ["CRI"], "vacancia": None,
                "inadimplencia": "0%", "numero_imoveis": None,
                "evidencias": [{"campo": "inadimplencia",
                                "trecho": "inadimplencia de 0%"}],
            },
            "extracao_estruturada": {
                "fundo_papel": True, "alavancagem_pct": 12.5,
                "walt_anos": None, "inquilinos": [],
                "data_referencia": "2026-11-30",
                "evidencias": [{"campo": "alavancagem_pct",
                                "trecho": "alavancagem de 12,5%"}],
            },
            "documento": "gerencial 2026-11 id_b3 999",
        }

    def test_uniao_neon_gerencial_papel_completo(self):
        dados, evidencias, meta = montar_dados_fii(self._fontes_papel())
        self.assertEqual("Papel", meta["tipo_fundo"])
        self.assertEqual(0.93, dados["pvp"])
        self.assertEqual(123.0, dados["patrimonio_liquido"])
        self.assertNotIn("numero_imoveis", dados)
        resultado = avaliar_completude("FII", dados, evidencias,
                                       tipo_fundo=meta["tipo_fundo"])
        self.assertEqual("COMPLETO", resultado["status"])

    def test_tijolo_concentracao_do_maior_inquilino(self):
        fontes = self._fontes_papel()
        fontes["taxonomia"] = {"classe": "Tijolo", "segmento": "Logística",
                               "fonte": "CATALOGO_FII_VERIFICADO"}
        fontes["snapshot"].update({"qtd_imoveis": 14, "walt": "4,4 anos",
                                   "alavancagem": "3,9%"})
        fontes["extracao_gerencial"] = {
            "segmentos": ["Logístico"], "vacancia": "1,1%",
            "inadimplencia": None, "numero_imoveis": 14,
            "evidencias": [
                {"campo": "vacancia", "trecho": "vacancia de 1,1%"},
                {"campo": "numero_imoveis", "trecho": "14 imoveis"},
            ],
        }
        fontes["extracao_estruturada"] = {
            "fundo_papel": False, "alavancagem_pct": None,
            "walt_anos": 4.4,
            "inquilinos": [{"nome": "A", "pct_receita": 30.0},
                           {"nome": "B", "pct_receita": 12.0}],
            "data_referencia": "2026-11-30",
            "evidencias": [
                {"campo": "walt_anos", "trecho": "WALT de 4,4 anos"},
                {"campo": "inquilinos", "trecho": "A responde por 30%"},
            ],
        }
        dados, evidencias, meta = montar_dados_fii(fontes)
        self.assertEqual(30.0, dados["concentracao_locatarios"])
        resultado = avaliar_completude("FII", dados, evidencias,
                                       tipo_fundo=meta["tipo_fundo"])
        self.assertEqual(["inadimplencia"], resultado["campos_pendentes"])
        self.assertEqual("PARCIAL", resultado["status"])

    def test_sem_fontes_nao_inventa_nada(self):
        dados, evidencias, meta = montar_dados_fii({})
        self.assertEqual({}, dados)
        resultado = avaliar_completude("FII", dados, evidencias)
        self.assertEqual("SEM_DADOS", resultado["status"])


if __name__ == "__main__":
    unittest.main()

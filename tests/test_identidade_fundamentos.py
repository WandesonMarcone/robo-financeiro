import unittest
import pandas as pd
from services.identidade_fundamentos_acoes import IdentidadeFCA, mapa_fca
from scripts.notificar_fundamentos import mensagem

class TestIdentidade(unittest.TestCase):
    def test_mapa_oficial_e_ambiguidade(self):
        geral = pd.DataFrame([{"CNPJ_Companhia": c, "Setor_Atividade": "Financeiro"} for c in ("28.195.667/0001-06", "05.878.397/0001-32")])
        valores = pd.DataFrame([{"CNPJ_Companhia": c, "Codigo_Negociacao": t, "Valor_Mobiliario": "Ações Ordinárias", "Mercado": "Bolsa"} for c,t in [("28.195.667/0001-06","ABCB4"),("05.878.397/0001-32","ALOS3"),("28.195.667/0001-06","AMB3"),("05.878.397/0001-32","AMB3")]])
        mapa = mapa_fca(geral, valores)
        self.assertEqual(mapa["ABCB4"]["cnpj"], "28195667000106")
        self.assertEqual(mapa["ALOS3"]["cnpj"], "05878397000132")
        self.assertNotIn("AMB3", mapa)

    def test_por_cnpj_resolve_emissor_fora_do_vinculo_por_ticker(self):
        # CSNA3/RAIZ55: o ticker não entra no mapa (tipo/mercado fora
        # do filtro), mas o emissor está no cadastro geral do FCA.
        geral = pd.DataFrame([
            {"CNPJ_Companhia": "11.222.333/0001-81",
             "Nome_Empresarial": "Companhia Siderurgica Exemplo"},
            {"CNPJ_Companhia": "12.345.678/0001-95",
             "Nome_Empresarial": "Raizen Exemplo Energia"},
            {"CNPJ_Companhia": "12.345.678/0001-95",
             "Nome_Empresarial": "Nome Divergente"},
        ])
        valores = pd.DataFrame([
            {"CNPJ_Companhia": "11.222.333/0001-81",
             "Codigo_Negociacao": "CSNA3", "Valor_Mobiliario": "Debêntures",
             "Mercado": "Bolsa"},
        ])
        resolver = IdentidadeFCA()
        resolver.coletor = type("Coletor", (), {
            "baixar_dataframes": lambda self, ano: (geral, valores, None)})()
        self.assertIsNone(resolver("CSNA3"))
        identidade = resolver.por_cnpj("CSNA3", "11222333000181")
        self.assertEqual(identidade["cnpj"], "11222333000181")
        self.assertEqual(identidade["nome_emissor"],
                         "Companhia Siderurgica Exemplo")
        self.assertEqual(identidade["fonte_cadastro"], "FCA_CVM_POR_CNPJ")
        # CNPJ inválido, ausente ou com nome divergente: sem chute.
        self.assertIsNone(resolver.por_cnpj("CSNA3", "11111111000111"))
        self.assertIsNone(resolver.por_cnpj("CSNA3", None))
        self.assertIsNone(resolver.por_cnpj("RAIZ55", "12345678000195"))

    def test_resumo_nao_oculta_falha(self):
        s = mensagem({"universo":135,"processados":[{"ticker":"ABCB4","estado":"FALHA","detalhe":{"motivo":"CNPJ ausente"}}],"falhas":["ABCB4"]})
        self.assertIn("ABCB4", s)
        self.assertIn("CNPJ não confirmado", s)
        self.assertNotIn("fundamentos,", s)

    def test_resumo_exibe_progresso_do_universo(self):
        s = mensagem({
            "universo": 135, "processados": [], "falhas": [],
            "progresso": {"total": 135, "concluidos": 8, "ok": 5, "parciais": 3, "falhas": 2, "pendentes": 125},
        })
        self.assertIn("8/135", s)
        self.assertLess(len(s), 160)

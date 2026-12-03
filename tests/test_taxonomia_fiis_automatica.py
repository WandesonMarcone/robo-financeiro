import unittest
from unittest.mock import Mock, patch

from services.taxonomia_fiis_automatica import (
    SEGMENTOS_FII_VERIFICADOS, corrigir_taxonomia_fiis, resolver_classificacao,
)


class TaxonomiaFiisAutomaticaTests(unittest.TestCase):
    def test_catalogo_cobre_fiis_monitorados_sem_taxonomia(self):
        esperados = {
            "GGRC11", "BTLG11", "CLIN11", "RBRY11", "VGIR11", "CVBI11",
            "KNUQ11", "KNHF11", "MCCI11", "KNSC11", "HSRE11", "KNIP11",
            "KNHY11", "HGRU11", "HGLG11", "KNRI11", "SNEL11", "CPTS11",
            "ALZR11", "BTRU11", "KNCR11", "TRXF11", "PMLL11",
        }
        self.assertEqual(esperados, set(SEGMENTOS_FII_VERIFICADOS))
        for ticker, segmento in SEGMENTOS_FII_VERIFICADOS.items():
            self.assertIsNotNone(resolver_classificacao(ticker, "N/D", "N/D", segmento))

    def test_recupera_logistica_com_evidencia(self):
        self.assertEqual(
            resolver_classificacao("HGLG11", "N/A", "N/A", "Logística"),
            ("Tijolo", "Logística"),
        )

    def test_recupera_cri_sem_chamar_de_tijolo(self):
        self.assertEqual(
            resolver_classificacao("KNCR11", "", "", "Recebíveis Imobiliários / CRI"),
            ("Papel", "CRI"),
        )

    def test_preserva_classificacao_ja_confirmada(self):
        self.assertIsNone(
            resolver_classificacao("XPML11", "Tijolo", "Shoppings", "Logística"),
        )

    def test_sem_fonte_nao_inventa(self):
        self.assertIsNone(resolver_classificacao("TEST11", "N/A", "N/A", ""))

    def test_nan_da_fonte_nao_e_segmento(self):
        self.assertIsNone(resolver_classificacao("TEST11", "N/D", "N/D", "nan"))

    def test_classificacao_existente_e_nova_chegam_ao_catalogo_sem_inventar_setor(self):
        aba = Mock()
        aba.get_all_values.return_value = [
            ["Ticker", "Tipo", "Segmento"],
            ["BTLG11", "Tijolo", "Logística"],
            ["ALZR11", "N/D", "N/D"],
            ["GARE11", "N/D", "N/D"],
        ]
        planilha = Mock()
        planilha.worksheet.return_value = aba
        with patch("services.taxonomia_fiis_automatica._documentos_por_ticker", return_value={}), \
             patch("services.taxonomia_fiis_automatica._tickers_manualmente_bloqueados", return_value=set()), \
             patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis", return_value=2) as sincronizar:
            resultado = corrigir_taxonomia_fiis(
                planilha=planilha, segmentos={"ALZR11": "Misto"}
            )
        sincronizar.assert_called_once_with({"BTLG11": "Logística", "ALZR11": "Misto"}, set())
        self.assertEqual(resultado["sem_evidencia"], ["GARE11"])
        self.assertEqual(resultado["quantidade_catalogo_atualizada"], 2)
        self.assertEqual(resultado["quantidade_corrigida"], 1)

    def test_titulo_oficial_corrige_classificacao_antiga_divergente(self):
        from services.taxonomia_controlada import classificar_texto_fii
        trecho = ("FII BTG Pactual Logística BTLG 11 Relatório Mensal Novembro 2026. "
                  "O fundo conta com 35 imóveis logísticos. Carteira de CRI de outro fundo.")
        evidencia = classificar_texto_fii(trecho, "Relatorio Gerencial")
        self.assertEqual(evidencia.segmento, "Logística")
        self.assertEqual(evidencia.fonte, "TITULO_RELATORIO_GERENCIAL")
        doc = Mock(id=10, ativo_id=20, tipo_documento="Relatorio Gerencial",
                   texto_extraido=trecho, resumo_ia="", assunto="", data_publicacao="2026-11-30")
        aba = Mock()
        aba.get_all_values.return_value = [["Ticker", "Tipo", "Segmento"],
                                           ["BTLG11", "Híbrido", "Multicategoria"]]
        planilha = Mock()
        planilha.worksheet.return_value = aba
        with patch("services.taxonomia_fiis_automatica._documentos_por_ticker", return_value={"BTLG11": [doc]}), \
             patch("services.taxonomia_fiis_automatica._tickers_manualmente_bloqueados", return_value=set()), \
             patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis", return_value=1) as sincronizar, \
             patch("services.taxonomia_fiis_automatica._registrar_evidencias"):
            resultado = corrigir_taxonomia_fiis(planilha=planilha)
        sincronizar.assert_called_once_with({"BTLG11": "Logística"}, {"BTLG11"})
        self.assertEqual(resultado["quantidade_corrigida"], 1)
        self.assertEqual(aba.batch_update.call_args.args[0][1]["values"], [["Logística"]])

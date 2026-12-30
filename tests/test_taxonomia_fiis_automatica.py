import unittest
from unittest.mock import Mock, patch

from services.taxonomia_fiis_automatica import (
    CLASSIFICACOES_FII_VERIFICADAS, SEGMENTOS_FII_VERIFICADOS,
    corrigir_taxonomia_fiis, resolver_classificacao,
    resolver_classificacao_verificada,
)


class TaxonomiaFiisAutomaticaTests(unittest.TestCase):
    def test_catalogo_cobre_identidades_vigentes_e_preserva_aliases(self):
        from datetime import date
        from modules.identidade_fiis import tickers_fiis_vigentes
        atuais = tickers_fiis_vigentes(CLASSIFICACOES_FII_VERIFICADAS, date(2026, 12, 30))
        self.assertEqual(34, len(atuais))
        self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS["CVBI11"], ("Papel", "CRI"))
        self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS["PCIP11"], ("Papel", "CRI"))
        self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS["HSRE11"], ("Híbrido", "Misto"))
        self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS["BTRU11"], ("Tijolo", "Renda Urbana"))
        self.assertNotIn("CVBI11", atuais)
        self.assertNotIn("HSRE11", atuais)
        self.assertEqual(set(CLASSIFICACOES_FII_VERIFICADAS),
                         set(SEGMENTOS_FII_VERIFICADOS))
        for ticker, (tipo, segmento) in CLASSIFICACOES_FII_VERIFICADAS.items():
            self.assertEqual(
                resolver_classificacao_verificada(ticker, "N/D", "N/D"),
                (tipo, segmento), ticker)

    def test_casos_conhecidos_papel_e_tijolo(self):
        # Regressão itens 29/49: papel aparecia como Tijolo porque o
        # Fundamentus devolve "Multicategoria"/"Logística" para os dois.
        for ticker in ("KNSC11", "KNCR11", "VGIR11", "MCCI11", "MXRF11", "CVBI11"):
            self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS[ticker][0], "Papel", ticker)
        for ticker in ("HGLG11", "XPLG11", "GGRC11", "TRXF11", "GARE11"):
            self.assertEqual(CLASSIFICACOES_FII_VERIFICADAS[ticker][0], "Tijolo", ticker)

    def test_catalogo_corrige_legado_divergente_e_preserva_igual(self):
        self.assertEqual(
            resolver_classificacao_verificada("KNSC11", "Tijolo", "Multicategoria"),
            ("Papel", "CRI"))
        self.assertIsNone(
            resolver_classificacao_verificada("KNSC11", "Papel", "CRI"))
        self.assertIsNone(
            resolver_classificacao_verificada("NOVO11", "Tijolo", "Logística"))

    def test_segmento_de_atuacao_sozinho_nao_prova_tipo(self):
        # "Logística"/"Multicategoria" são segmento, não mandato:
        # MXRF11 (papel) e XPLG11 (tijolo) têm o mesmo rótulo na fonte.
        for segmento in ("Logística", "Multicategoria", "Shoppings"):
            self.assertIsNone(
                resolver_classificacao("NOVO11", "N/A", "N/A", segmento), segmento)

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
             patch("services.taxonomia_fiis_automatica._ativos_fii_por_ticker", return_value={}), \
             patch("services.taxonomia_fiis_automatica._evidencias_ja_registradas", return_value=set()), \
             patch("services.taxonomia_fiis_automatica._registrar_evidencias"), \
             patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis", return_value=3) as sincronizar:
            resultado = corrigir_taxonomia_fiis(
                planilha=planilha, segmentos={"ALZR11": "Misto"}
            )
        sincronizar.assert_called_once_with(
            {"BTLG11": "Logística", "ALZR11": "Misto", "GARE11": "Logística"},
            {"ALZR11", "BTLG11", "GARE11"})
        self.assertEqual(resultado["sem_evidencia"], [])
        self.assertEqual(resultado["quantidade_catalogo_atualizada"], 3)
        # ALZR11 (N/D -> catálogo) e GARE11 (N/D -> catálogo); BTLG11 já estava certo.
        self.assertEqual(resultado["quantidade_corrigida"], 2)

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
             patch("services.taxonomia_fiis_automatica._ativos_fii_por_ticker", return_value={}), \
             patch("services.taxonomia_fiis_automatica._evidencias_ja_registradas", return_value=set()), \
             patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis", return_value=1) as sincronizar, \
             patch("services.taxonomia_fiis_automatica._registrar_evidencias"):
            resultado = corrigir_taxonomia_fiis(planilha=planilha)
        sincronizar.assert_called_once_with({"BTLG11": "Logística"}, {"BTLG11"})
        self.assertEqual(resultado["quantidade_corrigida"], 1)
        self.assertEqual(aba.batch_update.call_args.args[0][1]["values"], [["Logística"]])

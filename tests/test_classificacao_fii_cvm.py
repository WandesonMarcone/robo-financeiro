"""Classificação de FII: composição CVM + precedência na correção.

Casos conhecidos (itens 29/49): papel KNSC11/KNCR11/VGIR11/MCCI11/
MXRF11/CVBI11; tijolo HGLG11/XPLG11/GGRC11/TRXF11/GARE11. Percentuais
abaixo são os do informe mensal CVM de out/2026 (total investido).
"""
import unittest
from unittest.mock import Mock, patch

from services.classificacao_fii_cvm import derivar_classificacao_composicao
from services.taxonomia_fiis_automatica import corrigir_taxonomia_fiis


def _linha(imoveis=0, papel=0, cotas=0, spe=0, total=100.0):
    return {
        "Data_Referencia": "2026-10-01", "Versao": "1",
        "Total_Investido": str(total),
        "Direitos_Bens_Imoveis": str(imoveis),
        "CRI_CRA": str(papel), "FII": str(cotas),
        "Cotas_Sociedades_Atividades_FII": str(spe),
    }


class DerivacaoComposicaoTests(unittest.TestCase):
    def test_papel_dominante_classifica_papel(self):
        # KNSC11 out/2026: CRI 94,5% + LCI 1,7%.
        tipo, segmento, _ev = derivar_classificacao_composicao(
            _linha(papel=96.2, cotas=3.8), "Multicategoria")
        self.assertEqual((tipo, segmento), ("Papel", "CRI"))
        # MXRF11: papel 75% mesmo com segmento de atuação "Logística".
        tipo, segmento, _ev = derivar_classificacao_composicao(
            _linha(imoveis=5.8, papel=75.0, cotas=13.9, spe=5.3), "Logística")
        self.assertEqual((tipo, segmento), ("Papel", "CRI"))

    def test_imoveis_dominantes_classificam_tijolo(self):
        # HGLG11/XPLG11/GGRC11/TRXF11 out/2026.
        for linha, segmento_atuacao in (
            (_linha(imoveis=82.0, papel=0.1, cotas=1.5, spe=16.4), "Multicategoria"),
            (_linha(imoveis=94.1, cotas=5.9), "Logística"),
            (_linha(imoveis=60.9, papel=0.8, cotas=30.6, spe=7.7), "Multicategoria"),
            (_linha(imoveis=65.6, papel=3.2, cotas=23.2, spe=8.0), "Multicategoria"),
        ):
            derivada = derivar_classificacao_composicao(linha, segmento_atuacao)
            self.assertIsNotNone(derivada)
            self.assertEqual(derivada[0], "Tijolo")

    def test_carteira_via_cotas_nao_inventa_mandato(self):
        # GARE11 (tijolo) tem 73% em cotas de FIIs; CPTS11 (papel) 80%.
        # Composição sozinha não distingue: None, quem resolve é o catálogo.
        self.assertIsNone(derivar_classificacao_composicao(
            _linha(imoveis=18.4, papel=8.5, cotas=73.1), "Multicategoria"))
        self.assertIsNone(derivar_classificacao_composicao(
            _linha(papel=19.9, cotas=80.1), "Outros"))

    def test_sem_total_nao_classifica(self):
        self.assertIsNone(derivar_classificacao_composicao(_linha(total=0)))
        self.assertIsNone(derivar_classificacao_composicao(None))


def _planilha(linhas):
    aba = Mock()
    aba.get_all_values.return_value = [["Ticker", "Tipo", "Segmento"]] + linhas
    planilha = Mock()
    planilha.worksheet.return_value = aba
    return planilha, aba


def _corrigir(planilha, **kwargs):
    with patch("services.taxonomia_fiis_automatica._documentos_por_ticker",
               return_value={}), \
         patch("services.taxonomia_fiis_automatica._tickers_manualmente_bloqueados",
               return_value=kwargs.pop("bloqueados", set())), \
         patch("services.taxonomia_fiis_automatica._ativos_fii_por_ticker",
               return_value=kwargs.pop("ativos", {})), \
         patch("services.taxonomia_fiis_automatica._evidencias_ja_registradas",
               return_value=set()), \
         patch("services.taxonomia_fiis_automatica._registrar_evidencias") as registrar, \
         patch("services.taxonomia_fiis_automatica._sincronizar_catalogo_fiis",
               return_value=0):
        resultado = corrigir_taxonomia_fiis(planilha=planilha, **kwargs)
    return resultado, registrar


class CorrecaoPrecedenciaTests(unittest.TestCase):
    def test_catalogo_corrige_tijolo_errado_do_legado(self):
        planilha, aba = _planilha([
            ["KNSC11", "Tijolo", "Multicategoria"],
            ["MXRF11", "Tijolo", "Logística"],
            ["HGLG11", "Tijolo", "Multicategoria"],
        ])
        resultado, registrar = _corrigir(
            planilha, ativos={"KNSC11": (1, None), "MXRF11": (2, None),
                              "HGLG11": (3, None)})
        corrigidos = {c["ticker"]: (c["tipo"], c["segmento"])
                      for c in resultado["corrigidos"]}
        self.assertEqual(corrigidos["KNSC11"], ("Papel", "CRI"))
        self.assertEqual(corrigidos["MXRF11"], ("Papel", "CRI"))
        self.assertEqual(corrigidos["HGLG11"], ("Tijolo", "Logística"))
        # Evidência registrada p/ carteira consumir (sem documento).
        evidencias = registrar.call_args.args[0]
        self.assertEqual({e["classe"] for e in evidencias}, {"Papel", "Tijolo"})
        self.assertTrue(all(e["documento_id"] is None for e in evidencias))

    def test_bloqueio_manual_vence_catalogo(self):
        planilha, aba = _planilha([["KNSC11", "Híbrido", "Misto"]])
        resultado, _registrar = _corrigir(planilha, bloqueados={"KNSC11"})
        self.assertEqual(resultado["quantidade_corrigida"], 0)
        aba.batch_update.assert_not_called()

    def test_cvm_preenche_ausencia_mas_nao_sobrescreve_valido(self):
        cnpj = "12345678000190"
        composicoes = {cnpj: (_linha(papel=90.0, cotas=10.0), "Multicategoria")}
        planilha, _aba = _planilha([
            ["NOVO11", "N/D", "N/D"],
            ["OUTR11", "Tijolo", "Logística"],
        ])
        resultado, _registrar = _corrigir(
            planilha, usar_contingencia=True, segmentos={},
            composicoes_cvm=composicoes,
            ativos={"NOVO11": (1, cnpj), "OUTR11": (2, cnpj)})
        corrigidos = {c["ticker"]: c for c in resultado["corrigidos"]}
        self.assertEqual(corrigidos["NOVO11"]["tipo"], "Papel")
        self.assertEqual(corrigidos["NOVO11"]["fonte"],
                         "CVM_COMPOSICAO_INFORME_MENSAL")
        self.assertNotIn("OUTR11", corrigidos)


if __name__ == "__main__":
    unittest.main()

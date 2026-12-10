import unittest

from pipeline_dados.tipos_documento import normalizar_tipo_documento, tipo_por_assunto_acao


class TestTiposDocumentoAcao(unittest.TestCase):
    def test_itr_e_dfp_sao_demonstracoes_financeiras(self):
        for bruto in (
            "ITR",
            "DFP",
            "Informações Trimestrais",
            "Demonstrações Financeiras Trimestrais",
            "Demonstrações Financeiras Padronizadas",
        ):
            self.assertEqual(
                normalizar_tipo_documento(bruto, "ACAO"),
                "Demonstracoes Financeiras",
            )

    def test_resultado_trimestral_e_apresentacao(self):
        self.assertEqual(
            normalizar_tipo_documento("Resultados Trimestrais", "ACAO"),
            "Apresentação de Resultados",
        )


    def test_apresentacao_do_resultado_e_reclassificada_pelo_assunto(self):
        self.assertEqual(
            tipo_por_assunto_acao("Apresentação do Resultado 2T26"),
            "Apresentação de Resultados",
        )
        self.assertIsNone(tipo_por_assunto_acao("Apresentação Institucional 1T26"))

class TestTiposDocumentoFII(unittest.TestCase):
    def test_esclarecimentos_de_consulta_b3_cvm_e_esclarecimento(self):
        self.assertEqual(
            normalizar_tipo_documento("Esclarecimentos de consulta B3 / CVM", "FII"),
            "Esclarecimento",
        )

    def test_tipos_novos_do_catalogo_sao_reconhecidos_pelo_proprio_nome(self):
        for rotulo in (
            "Relatório do Representante de Cotistas",
            "Carta Consulta",
            "Sumário das Decisões",
            "Proposta do Administrador",
            "Rentabilidade",
        ):
            self.assertEqual(normalizar_tipo_documento(rotulo, "FII"), rotulo)

    def test_rotulos_do_grupo_1_sao_normalizados(self):
        casos = {
            "Comunicado ao Mercado": "Comunicado ao Mercado",
            "Ata de Assembleia": "Ata de Assembleia",
            "Assembleia Geral": "Assembleia Geral",
            "Laudo de Avaliacao": "Laudo de Avaliacao",
            "Oferta Publica": "Oferta Publica",
            "Relatorio Anual": "Relatorio Anual",
            "Relatorio do Administrador": "Relatorio do Administrador",
            "Regulamento": "Regulamento",
            "Prospecto": "Prospecto",
            "Alteracao de Regulamento": "Alteracao de Regulamento",
            # Comportamento pre-existente do normalizador: a regra de familia
            # ("cota" + "emissao" -> "Nova Emissao de Cotas") roda antes do
            # mapa oficial, entao ate o nome oficial "Proposta Emissão de
            # Cotas" colapsa para "Nova Emissao de Cotas". O documento
            # continua sendo coletado (Nova Emissao esta no allowlist); mudar
            # a precedencia e follow-up, nao parte desta PR.
            "Proposta Emissão de Cotas": "Nova Emissao de Cotas",
            "Anúncio de Início de Distribuição": "Nova Emissao de Cotas",
        }
        for bruto, esperado in casos.items():
            with self.subTest(bruto=bruto):
                self.assertEqual(normalizar_tipo_documento(bruto, "FII"), esperado)


if __name__ == "__main__":
    unittest.main()

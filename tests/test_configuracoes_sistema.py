import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline_dados.banco_dados import Base
from services.configuracoes_sistema import (
    TIPOS_DOCUMENTOS_PADRAO,
    definir_janela_documentos_dias,
    definir_regras_documentos,
    definir_tipos_documentos,
    obter_janela_documentos_dias,
    obter_regras_documentos,
    obter_tipos_documentos,
    tipo_documento_permitido,
)


class ConfiguracoesSistemaTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()

    def tearDown(self):
        self.session.close()

    def test_defaults_to_30_days_and_persists_120(self):
        self.assertEqual(obter_janela_documentos_dias(self.session), 30)
        result = definir_janela_documentos_dias(120, self.session)
        self.assertEqual(result["days"], 120)
        self.assertEqual(obter_janela_documentos_dias(self.session), 120)

    def test_rejects_out_of_range_values(self):
        with self.assertRaises(ValueError):
            definir_janela_documentos_dias(0, self.session)
        with self.assertRaises(ValueError):
            definir_janela_documentos_dias(366, self.session)

    def test_definir_tipos_preserva_classe_nao_informada(self):
        # Salva os tipos das duas classes e depois atualiza so ACAO: FII nao pode ser zerado.
        definir_tipos_documentos(
            {"ACAO": ["Fato Relevante"], "FII": ["Informe Mensal"]}, self.session
        )
        resultado = definir_tipos_documentos({"ACAO": ["Comunicado ao Mercado"]}, self.session)
        self.assertEqual(resultado["ACAO"], ["Comunicado ao Mercado"])
        self.assertEqual(resultado["FII"], ["Informe Mensal"])
        self.assertEqual(obter_tipos_documentos(self.session)["FII"], ["Informe Mensal"])

    def test_definir_regras_preserva_classe_nao_informada(self):
        # Salva as regras das duas classes e depois atualiza so ACAO: FII nao pode voltar ao padrao.
        definir_regras_documentos(
            {
                "ACAO": {"days": 14, "types": ["Fato Relevante"]},
                "FII": {"days": 60, "types": ["Informe Mensal"]},
            },
            self.session,
        )
        resultado = definir_regras_documentos(
            {"ACAO": {"days": 7, "types": ["Comunicado ao Mercado"]}}, self.session
        )
        self.assertEqual(resultado["ACAO"], {"days": 7, "types": ["Comunicado ao Mercado"]})
        self.assertEqual(resultado["FII"], {"days": 60, "types": ["Informe Mensal"]})
        self.assertEqual(obter_regras_documentos(self.session)["FII"], {"days": 60, "types": ["Informe Mensal"]})

    def test_regras_padrao_fii_contem_os_tipos_novos(self):
        # Sessao fresca, sem nada salvo: valem os padroes.
        regras = obter_regras_documentos(self.session)
        tipos = regras["FII"]["types"]
        novos = [
            "Comunicado ao Mercado",
            "Ata de Assembleia",
            "Assembleia Geral",
            "Nova Emissao de Cotas",
            "Oferta Publica",
            "Proposta Emissão de Cotas",
            "Laudo de Avaliacao",
            "Relatorio Anual",
            "Relatorio do Administrador",
            "Regulamento",
            "Prospecto",
            "Alteracao de Regulamento",
            "Relatório do Representante de Cotistas",
            "Carta Consulta",
            "Sumário das Decisões",
            "Proposta do Administrador",
            "Rentabilidade",
        ]
        self.assertEqual(len(TIPOS_DOCUMENTOS_PADRAO["FII"]), 27)
        for tipo in novos:
            self.assertIn(tipo, tipos)
            self.assertTrue(tipo_documento_permitido(tipo, "FII", self.session))
        for tipo in (
            "Comunicado ao Mercado",
            "Ata de Assembleia",
            "Oferta Publica",
            "Rentabilidade",
        ):
            self.assertTrue(tipo_documento_permitido(tipo, "FII", self.session))
        self.assertFalse(tipo_documento_permitido("Outros", "FII", self.session))

    def test_definir_regras_lista_vazia_desliga_a_classe_informada(self):
        # Desmarcar todos os tipos de uma classe (lista vazia) desliga a coleta dela,
        # sem tocar na outra classe.
        definir_regras_documentos(
            {
                "ACAO": {"days": 30, "types": ["Fato Relevante"]},
                "FII": {"days": 30, "types": ["Informe Mensal"]},
            },
            self.session,
        )
        resultado = definir_regras_documentos({"FII": {"days": 30, "types": []}}, self.session)
        self.assertEqual(resultado["FII"], {"days": 30, "types": []})
        self.assertEqual(resultado["ACAO"], {"days": 30, "types": ["Fato Relevante"]})


if __name__ == "__main__":
    unittest.main()

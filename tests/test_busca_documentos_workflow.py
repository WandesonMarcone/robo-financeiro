import os
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from services.admin_api import admin_api
from services.github_actions import disparar_busca_documentos


class GithubDocumentosDispatchTest(unittest.TestCase):
    @patch("services.github_actions.requests.post")
    def test_dispara_acoes_e_fiis_no_workflow_documental(self, post):
        post.return_value = Mock(status_code=204, text="")
        with patch.dict(os.environ, {"GITHUB_ACTIONS_TOKEN": "segredo", "GITHUB_REPOSITORY": "dono/repo"}, clear=False):
            ok, mensagem = disparar_busca_documentos(["FII", "ACAO"])
        self.assertTrue(ok)
        self.assertIn("enfileirada", mensagem)
        self.assertEqual(post.call_args.kwargs["json"]["inputs"], {"modo": "descobrir", "classes": "ambos"})
        self.assertTrue(post.call_args.args[0].endswith("/varredura-fnet-diaria.yml/dispatches"))

    def test_rejeita_classe_desconhecida(self):
        ok, mensagem = disparar_busca_documentos(["ETF"])
        self.assertFalse(ok)
        self.assertIn("Ações", mensagem)


class AdminBuscaDocumentosWorkflowTest(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(admin_api)
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer teste"}

    @patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "teste"}, clear=False)
    @patch("services.admin_api.threading.Thread")
    @patch("services.historico_operacional.concluir_evento")
    @patch("services.historico_operacional.registrar_progresso")
    @patch("services.historico_operacional.iniciar_evento", return_value=91)
    @patch("services.github_actions.disparar_busca_documentos", return_value=(True, "ok"))
    @patch("services.configuracoes_sistema.definir_janela_documentos_dias")
    @patch("services.configuracoes_sistema.definir_regras_documentos")
    @patch("services.configuracoes_sistema.obter_regras_documentos")
    def test_salva_selecao_e_dispara_workflow(self, obter, definir, definir_janela, disparar, iniciar, progresso, concluir, thread):
        obter.return_value = {
            "ACAO": {"days": 30, "types": ["Fato Relevante"]},
            "FII": {"days": 30, "types": ["Informe Mensal"]},
        }
        resposta = self.client.post("/api/admin/commands", headers=self.headers, json={
            "action": "buscar_documentos_workflow",
            "asset_classes": ["ACAO"],
            "document_types": {"ACAO": ["Fato Relevante"]},
            "days": 14,
        })
        self.assertEqual(resposta.status_code, 202)
        regras = definir.call_args.args[0]
        self.assertEqual(regras["ACAO"], {"days": 14, "types": ["Fato Relevante"]})
        self.assertEqual(regras["FII"], {"days": 30, "types": ["Informe Mensal"]})
        # Item 40: a janela global nao e mais gravada a parte — ela e
        # espelho derivado das regras por classe (definir_regras).
        definir_janela.assert_not_called()
        disparar.assert_called_once_with(["ACAO"])
        thread.return_value.start.assert_called_once()

    @patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "teste"}, clear=False)
    @patch("services.github_actions.disparar_busca_documentos")
    @patch("services.configuracoes_sistema.obter_regras_documentos", return_value={})
    def test_exige_um_tipo_por_classe_selecionada(self, obter, disparar):
        resposta = self.client.post("/api/admin/commands", headers=self.headers, json={
            "action": "buscar_documentos_workflow",
            "asset_classes": ["FII"],
            "document_types": {"FII": []},
            "days": 30,
        })
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("ao menos um tipo", resposta.get_json()["message"])
        disparar.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Mitigação pequena do token único da Central (auditoria 15/12/2026).

Não troca o modelo de autenticação: só (1) compara o token em tempo
constante e (2) freia força bruta — 20 falhas em 10 minutos do mesmo IP
passam a responder 429. Token correto nunca é freado e limpa o contador.
"""
import os
import unittest
from unittest.mock import patch

from flask import Flask

from services import admin_api
from services.admin_api import admin_api as blueprint


def _cliente():
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    return app.test_client()


class TestFreioTokenAdmin(unittest.TestCase):
    def setUp(self):
        admin_api._FALHAS_TOKEN.clear()

    def test_token_correto_passa_e_errado_e_401(self):
        with patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "segredo"}), \
                patch("services.admin_api._saude_para_painel",
                      return_value={"nivel": "ok"}):
            cliente = _cliente()
            self.assertEqual(cliente.get("/api/admin/saude").status_code, 401)
            resposta = cliente.get(
                "/api/admin/saude",
                headers={"Authorization": "Bearer segredo"})
            self.assertEqual(resposta.status_code, 200)

    def test_forca_bruta_e_freada_com_429(self):
        with patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "segredo"}):
            cliente = _cliente()
            codigos = [
                cliente.get(
                    "/api/admin/saude",
                    headers={"Authorization": f"Bearer chute-{i}"},
                ).status_code
                for i in range(25)
            ]
            self.assertEqual(codigos[:20], [401] * 20)
            self.assertEqual(codigos[20:], [429] * 5)

    def test_acerto_limpa_contador_de_falhas(self):
        with patch.dict(os.environ, {"ADMIN_DASHBOARD_TOKEN": "segredo"}), \
                patch("services.admin_api._saude_para_painel",
                      return_value={"nivel": "ok"}):
            cliente = _cliente()
            for i in range(19):
                cliente.get("/api/admin/saude",
                            headers={"Authorization": f"Bearer chute-{i}"})
            self.assertEqual(
                cliente.get("/api/admin/saude",
                            headers={"Authorization": "Bearer segredo"}
                            ).status_code, 200)
            # Contador limpo: novas falhas voltam a ser 401, não 429.
            self.assertEqual(
                cliente.get("/api/admin/saude",
                            headers={"Authorization": "Bearer chute-x"}
                            ).status_code, 401)


if __name__ == "__main__":
    unittest.main()

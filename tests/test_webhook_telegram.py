"""Testes do webhook do Telegram (item 13): segredo do header sem quebrar a URL.

Cobrem os três problemas do desenho antigo:
1. caminho derivado do próprio segredo (definir o segredo mudava a URL);
2. remove_webhook() antes de registrar (janela sem webhook);
3. retorno antecipado quando a URL já era igual (segredo nunca atualizava).
"""
import hashlib
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from services.inicializacao_app import eh_wsgi_producao, em_teste
from services.webhook_telegram import (
    caminho_webhook,
    registrar_webhook,
    segredo_webhook_valido,
)

TOKEN_FAKE = "123456:token-fake-de-teste"
BASE = "https://exemplo.onrender.com"


class TestCaminhoWebhook(unittest.TestCase):
    def test_caminho_deriva_so_do_token_do_bot(self):
        esperado = "/telegram/" + hashlib.sha256(
            TOKEN_FAKE.encode("utf-8")
        ).hexdigest()
        self.assertEqual(caminho_webhook(TOKEN_FAKE), esperado)
        self.assertNotIn(TOKEN_FAKE, caminho_webhook(TOKEN_FAKE))

    def test_caminho_estavel_com_e_sem_segredo(self):
        sem_segredo = caminho_webhook(TOKEN_FAKE)
        with patch.dict(os.environ, {"TELEGRAM_WEBHOOK_SECRET": "segredo-x"}):
            com_segredo = caminho_webhook(TOKEN_FAKE)
        self.assertEqual(sem_segredo, com_segredo)

    def test_tokens_diferentes_geram_caminhos_diferentes(self):
        self.assertNotEqual(
            caminho_webhook(TOKEN_FAKE), caminho_webhook("999:outro-token")
        )


class TestSegredoWebhookValido(unittest.TestCase):
    def test_header_correto_aceito(self):
        self.assertTrue(segredo_webhook_valido("segredo-x", "segredo-x"))

    def test_header_ausente_rejeitado(self):
        self.assertFalse(segredo_webhook_valido("", "segredo-x"))
        self.assertFalse(segredo_webhook_valido(None, "segredo-x"))

    def test_header_incorreto_rejeitado(self):
        self.assertFalse(segredo_webhook_valido("segredo-y", "segredo-x"))

    def test_sem_segredo_configurado_preserva_comportamento_vigente(self):
        # Antes da configuração no Render: nenhum header é exigido.
        self.assertTrue(segredo_webhook_valido("", None))
        self.assertTrue(segredo_webhook_valido(None, ""))
        self.assertTrue(segredo_webhook_valido("qualquer", None))


class TestRegistrarWebhook(unittest.TestCase):
    def test_set_webhook_direto_sem_remove_previo(self):
        bot = MagicMock()
        caminho = caminho_webhook(TOKEN_FAKE)
        url = registrar_webhook(bot, BASE, caminho, "segredo-x")
        self.assertEqual(url, BASE + caminho)
        bot.set_webhook.assert_called_once_with(url=url, secret_token="segredo-x")
        bot.remove_webhook.assert_not_called()
        bot.get_webhook_info.assert_not_called()

    def test_sem_segredo_registra_sem_secret_token(self):
        bot = MagicMock()
        caminho = caminho_webhook(TOKEN_FAKE)
        registrar_webhook(bot, BASE + "/", caminho, None)
        bot.set_webhook.assert_called_once_with(
            url=BASE + caminho, secret_token=None
        )
        bot.remove_webhook.assert_not_called()

    def test_rotacao_de_segredo_atualiza_mesmo_com_url_igual(self):
        bot = MagicMock()
        caminho = caminho_webhook(TOKEN_FAKE)
        registrar_webhook(bot, BASE, caminho, "segredo-antigo")
        registrar_webhook(bot, BASE, caminho, "segredo-novo")
        registrar_webhook(bot, BASE, caminho, None)
        chamadas = [c.kwargs for c in bot.set_webhook.call_args_list]
        self.assertEqual(
            chamadas,
            [
                {"url": BASE + caminho, "secret_token": "segredo-antigo"},
                {"url": BASE + caminho, "secret_token": "segredo-novo"},
                {"url": BASE + caminho, "secret_token": None},
            ],
        )
        bot.remove_webhook.assert_not_called()


class TestMainUsaDesenhoNovo(unittest.TestCase):
    """Trava os três problemas no main.py (falharia no código antigo)."""

    @classmethod
    def setUpClass(cls):
        cls.fonte = (Path(__file__).resolve().parent.parent / "main.py").read_text(
            encoding="utf-8"
        )

    def test_caminho_derivado_do_token_nao_do_segredo(self):
        self.assertIn(
            "CAMINHO_WEBHOOK = caminho_webhook(config.TELEGRAM_BOT_TOKEN)",
            self.fonte,
        )

    def test_sem_remove_webhook_nem_retorno_antecipado(self):
        self.assertNotIn(".remove_webhook(", self.fonte)
        self.assertNotIn(".get_webhook_info(", self.fonte)

    def test_handler_rejeita_segredo_invalido_com_403(self):
        self.assertIn("segredo_webhook_valido(cabecalho_segredo, segredo_webhook)", self.fonte)
        self.assertIn('return "Erro", 403', self.fonte)


class TestBootProducaoNaoConfundeUnittestTransitivo(unittest.TestCase):
    """Regressão item 13: ``unittest`` em sys.modules não é teste.

    Em produção, ``unittest`` entra transitivamente (main →
    bot.callbacks_revisao → modules.GoogleDriveManager →
    googleapiclient.discovery → httplib2/pyparsing). A detecção antiga
    tratava isso como teste, o boot de produção nunca rodava sob
    gunicorn/Render e o ``setWebhook`` com ``secret_token`` nunca era
    chamado — o Telegram recebia 403 ao entregar updates.
    """

    def test_unittest_transitivo_nao_e_teste(self):
        self.assertFalse(
            em_teste(
                modulos={"unittest": object(), "gunicorn": object()},
                argv=["gunicorn"],
                environ={"RENDER": "true"},
            )
        )

    def test_wsgi_producao_com_unittest_transitivo(self):
        self.assertTrue(
            eh_wsgi_producao(
                "main",
                modulos={"unittest": object(), "gunicorn": object()},
                argv=["gunicorn"],
                environ={"RENDER": "true"},
            )
        )

    def test_pytest_continua_sendo_teste(self):
        self.assertTrue(
            em_teste(modulos={"pytest": object()}, argv=["pytest"], environ={})
        )
        self.assertTrue(
            em_teste(
                modulos={},
                argv=["pytest"],
                environ={"PYTEST_CURRENT_TEST": "x"},
            )
        )
        self.assertFalse(
            eh_wsgi_producao(
                "main",
                modulos={"pytest": object(), "gunicorn": object()},
                argv=["pytest"],
                environ={"RENDER": "true"},
            )
        )

    def test_unittest_runner_continua_sendo_teste(self):
        self.assertTrue(
            em_teste(
                modulos={"unittest": object()},
                argv=["/usr/lib/python3.12/unittest/__main__.py"],
                environ={},
            )
        )

    def test_main_nao_usa_presenca_de_unittest_como_teste(self):
        fonte = (Path(__file__).resolve().parent.parent / "main.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn('("unittest", "pytest", "_pytest")', fonte)
        self.assertIn("from services.inicializacao_app import eh_wsgi_producao", fonte)


if __name__ == "__main__":
    unittest.main()

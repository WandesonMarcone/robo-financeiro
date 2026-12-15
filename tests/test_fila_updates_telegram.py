"""Auditoria de segurança 15/12/2026, item (f): webhook não trava nem perde.

Fila serial em background com deduplicação por update_id; fila cheia pede
retry (503 no webhook) sem marcar o id; falha de handler não reexecuta.
"""
import threading
import unittest
from pathlib import Path

from services.fila_updates_telegram import (
    ACEITO,
    CHEIA,
    DUPLICADO,
    FilaUpdatesTelegram,
)


class TestFilaUpdates(unittest.TestCase):
    def test_processa_em_ordem_e_uma_vez(self):
        processados = []
        fila = FilaUpdatesTelegram(processados.append)
        self.assertEqual(ACEITO, fila.enfileirar(1, "a"))
        self.assertEqual(ACEITO, fila.enfileirar(2, "b"))
        self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        self.assertEqual(["a", "b"], processados)

    def test_retry_do_telegram_nao_reexecuta(self):
        processados = []
        fila = FilaUpdatesTelegram(processados.append)
        self.assertEqual(ACEITO, fila.enfileirar(10, "acao"))
        self.assertEqual(DUPLICADO, fila.enfileirar(10, "acao"))
        self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        self.assertEqual(["acao"], processados)

    def test_fila_cheia_nao_marca_id_e_retry_entra_depois(self):
        liberar = threading.Event()
        processados = []

        def processar(item):
            liberar.wait(timeout=5)
            processados.append(item)

        fila = FilaUpdatesTelegram(processar, tamanho_maximo=1)
        self.assertEqual(ACEITO, fila.enfileirar(1, "primeiro"))
        # Worker pega o primeiro e bloqueia; o segundo ocupa a fila (tamanho 1)
        # ou, se o worker ainda não pegou, o segundo já encontra a fila cheia.
        segundo = fila.enfileirar(2, "segundo")
        terceiro = fila.enfileirar(3, "terceiro")
        self.assertIn(CHEIA, (segundo, terceiro))
        liberar.set()
        self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        # O id recusado por fila cheia não ficou marcado: retry é aceito.
        recusado = 2 if segundo == CHEIA else 3
        self.assertEqual(ACEITO, fila.enfileirar(recusado, "retry"))
        self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        self.assertIn("retry", processados)

    def test_falha_de_handler_nao_trava_fila_nem_reexecuta(self):
        processados = []

        def processar(item):
            if item == "quebra":
                raise RuntimeError("falha interna")
            processados.append(item)

        fila = FilaUpdatesTelegram(processar)
        with self.assertLogs("robo.fila_updates", level="ERROR"):
            self.assertEqual(ACEITO, fila.enfileirar(1, "quebra"))
            self.assertEqual(ACEITO, fila.enfileirar(2, "depois"))
            self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        self.assertEqual(["depois"], processados)
        self.assertEqual(DUPLICADO, fila.enfileirar(1, "quebra"))

    def test_sem_update_id_aceita_sem_dedup(self):
        processados = []
        fila = FilaUpdatesTelegram(processados.append)
        self.assertEqual(ACEITO, fila.enfileirar(None, "x"))
        self.assertEqual(ACEITO, fila.enfileirar(None, "x"))
        self.assertTrue(fila.aguardar_esvaziar(timeout=5))
        self.assertEqual(["x", "x"], processados)


class TestMainUsaFila(unittest.TestCase):
    """Trava o desenho no main.py (falharia no código síncrono anterior)."""

    @classmethod
    def setUpClass(cls):
        cls.fonte = (Path(__file__).resolve().parent.parent / "main.py").read_text(
            encoding="utf-8"
        )

    def test_webhook_enfileira_em_vez_de_processar_sincrono(self):
        self.assertIn("_fila_updates.enfileirar(", self.fonte)
        trecho_handler = self.fonte.split("def webhook_handler():", 1)[1]
        trecho_handler = trecho_handler.split("@app.route('/')", 1)[0]
        self.assertNotIn("process_new_updates", trecho_handler)

    def test_fila_cheia_responde_503_para_retry(self):
        self.assertIn('return "Erro", 503', self.fonte)

    def test_json_invalido_responde_400_nao_200(self):
        self.assertIn('return "Erro", 400', self.fonte)

    def test_sem_log_de_chat_id_integral(self):
        self.assertNotIn("chat_id recebido", self.fonte)


class TestTimeoutProvedoresIa(unittest.TestCase):
    def test_clientes_com_timeout_e_sem_retry_interno(self):
        fonte = (
            Path(__file__).resolve().parent.parent / "modules" / "module_ia.py"
        ).read_text(encoding="utf-8")
        self.assertIn("_TIMEOUT_PROVEDOR_SEGUNDOS = 30.0", fonte)
        self.assertEqual(3, fonte.count("max_retries=0"))


if __name__ == "__main__":
    unittest.main()

"""Regressões para indisponibilidades temporárias da CVM."""

import unittest
from unittest.mock import Mock, patch

import requests

from atualizador_documentos import _baixar_pdf_cvm


class TesteDownloadCvmResiliente(unittest.TestCase):
    @patch("atualizador_documentos.requests.get")
    def test_bloqueia_origem_nao_oficial(self, get):
        self.assertIsNone(_baixar_pdf_cvm("https://example.org/doc.pdf")[0])
        get.assert_not_called()

    @patch("atualizador_documentos.requests.get")
    def test_recusa_html_e_fecha_resposta(self, get):
        resposta = get.return_value
        resposta.status_code = 200
        resposta.headers = {}
        resposta.iter_content.return_value = [b"<html>"]
        resultado = _baixar_pdf_cvm("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx")
        self.assertEqual(resultado, (None, "Resposta sem assinatura PDF", False))
        resposta.close.assert_called_once()
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    @patch("atualizador_documentos.requests.get")
    def test_recusa_pdf_acima_do_limite_com_motivo(self, get):
        resposta = get.return_value
        resposta.status_code = 200
        resposta.headers = {"Content-Length": str(33 * 1024 * 1024)}
        resultado = _baixar_pdf_cvm("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx")
        self.assertEqual(resultado, (None, "PDF acima de 32 MiB", False))
        resposta.iter_content.assert_not_called()
        resposta.close.assert_called_once()

    @patch("atualizador_documentos.time.sleep")
    @patch("atualizador_documentos.requests.get")
    def test_repete_timeout_e_recupera(self, get, _sleep):
        sucesso = Mock(status_code=200, content=b"%PDF-ok")
        sucesso.headers = {}
        sucesso.iter_content.return_value = [b"%PDF-ok"]
        get.side_effect = [requests.Timeout("CVM lenta"), sucesso]

        conteudo, erro, temporario = _baixar_pdf_cvm("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?numProtocolo=123")

        self.assertEqual(conteudo, b"%PDF-ok")
        self.assertIsNone(erro)
        self.assertFalse(temporario)
        self.assertEqual(get.call_count, 2)

    @patch("atualizador_documentos.time.sleep")
    @patch("atualizador_documentos.requests.get")
    def test_timeout_persistente_fica_para_proxima_rodada(self, get, _sleep):
        get.side_effect = requests.Timeout("CVM lenta")

        conteudo, erro, temporario = _baixar_pdf_cvm(
            "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?numProtocolo=123", tentativas=3
        )

        self.assertIsNone(conteudo)
        self.assertIn("Timeout", erro)
        self.assertTrue(temporario)
        self.assertEqual(get.call_count, 3)

    @patch("atualizador_documentos.requests.get")
    def test_erro_definitivo_nao_e_repetido(self, get):
        get.return_value = Mock(status_code=404, content=b"")

        conteudo, erro, temporario = _baixar_pdf_cvm("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?numProtocolo=123")

        self.assertIsNone(conteudo)
        self.assertEqual(erro, "HTTP 404")
        self.assertFalse(temporario)
        get.assert_called_once()


if __name__ == "__main__":
    unittest.main()

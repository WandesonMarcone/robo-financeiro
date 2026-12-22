"""O nome sozinho não autoriza reutilizar um arquivo."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class TestIntegridadeDrive(unittest.TestCase):
    def setUp(self):
        from modules.GoogleDriveManager import GoogleDriveManager
        self.gerente = GoogleDriveManager.__new__(GoogleDriveManager)
        self.gerente.service = Mock()
        self.api = self.gerente.service.files.return_value
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.arquivo = Path(pasta.name) / "arquivo.pdf"
        self.arquivo.write_bytes(b"%PDF-1.4")
        self.item = dict(webViewLink="link", sha256Checksum=hashlib.sha256(b"%PDF-1.4").hexdigest())

    def enviar(self):
        with patch("modules.GoogleDriveManager.MediaFileUpload"):
            return self.gerente._enviar_pdf(str(self.arquivo), "arquivo.pdf", "pasta", 10)

    def test_reaproveita_igual_na_segunda_pagina(self):
        self.api.list.return_value.execute.side_effect = [
            {"files": [dict(self.item, sha256Checksum="outro")], "nextPageToken": "2"},
            {"files": [self.item]}]
        self.assertEqual(self.enviar(), self.item)
        self.api.create.assert_not_called()

    def test_versao_diferente_preserva_anterior(self):
        self.api.list.return_value.execute.return_value = {"files": [dict(self.item, sha256Checksum="outro")]}
        self.api.create.return_value.execute.return_value = self.item
        self.assertEqual(self.enviar(), self.item)
        self.api.create.assert_called_once()
        self.api.update.assert_not_called()
        self.api.delete.assert_not_called()

    def test_consulta_incompleta_nao_gera_copia(self):
        self.api.list.return_value.execute.return_value = {"incompleteSearch": True}
        with self.assertRaises(RuntimeError):
            self.enviar()
        self.api.create.assert_not_called()

    def test_upload_sem_hash_nao_confirma(self):
        self.api.list.return_value.execute.return_value = {"files": []}
        self.api.create.return_value.execute.return_value = {"webViewLink": "link"}
        with self.assertRaises(RuntimeError):
            self.enviar()
        self.assertIsNone(self.gerente.ultimo_pdf)

import io
import unittest
from unittest.mock import Mock
from PIL import Image
from services.logos_fiis import alternativa, validar


class TestLogosFIIs(unittest.TestCase):
    def setUp(self):
        buf = io.BytesIO()
        img = Image.new("RGB", (80,80), "white")
        img.paste("green", (8,8,72,72))
        img.save(buf,"PNG")
        self.png = buf.getvalue()

    def test_site_oficial(self):
        ler = Mock(side_effect=[b'<img src="/logo-trxf11.png">', self.png])
        imagem, fonte = alternativa("TRXF11", None, ler)
        self.assertEqual(fonte, "site_fundo")
        self.assertEqual(Image.open(io.BytesIO(imagem)).format, "PNG")

    def test_descarta_terceiros(self):
        ler = Mock(return_value=b'<img src="https://example.org/logo-trxf11.png">')
        self.assertEqual(alternativa("TRXF11",None,ler),(None,None))
        ler.assert_called_once()

    def test_selo_da_gestora(self):
        imagem, fonte = alternativa("KNCR11","pk_teste",Mock(return_value=self.png))
        self.assertEqual(fonte, "gestora")
        self.assertEqual(Image.open(io.BytesIO(imagem)).size,(256,256))

    def test_invalida(self):
        self.assertIsNone(validar(b"<html>"))
        self.assertIsNone(validar(b"x"*2_100_000))

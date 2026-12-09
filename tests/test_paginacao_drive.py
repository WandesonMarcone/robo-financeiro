"""Paginação da listagem do Drive (item 77).

``GoogleDriveManager._listar_drive`` deve seguir ``nextPageToken`` até
acabar as páginas. Sem isso, pastas com mais arquivos que o ``page_size``
perdiam silenciosamente o restante: a pasta Ações tem 107 arquivos, só
os 100 primeiros voltavam e o sync apagava os 7 mais antigos do catálogo
(ABCB, ABEV, ASAI, BBAS, INTB, ITUB, PETR). Nenhum teste chama rede ou
Drive de verdade: tudo é mockado.
"""

import unittest
from unittest import mock

from modules.GoogleDriveManager import GoogleDriveManager


class Resposta:
    def __init__(self, dados):
        self.dados = dados

    def execute(self):
        return self.dados


def _arquivo(nome, indice):
    return {"id": f"id-{indice}", "name": nome, "mimeType": "image/png"}


class DriveFalso:
    """Drive falso cuja listagem devolve as páginas, por ``pageToken``."""

    def __init__(self, paginas, falhar_all_drives=False):
        self.paginas = list(paginas)
        self.falhar_all_drives = falhar_all_drives
        self.chamadas = []

    def files(self):
        return self

    def list(self, **kwargs):
        self.chamadas.append(dict(kwargs))
        if kwargs.get("corpora") == "allDrives" and self.falhar_all_drives:
            raise RuntimeError("allDrives indisponível")
        pagina = kwargs.get("pageToken")
        indice = 0 if pagina is None else int(pagina)
        return Resposta(self.paginas[indice])

    def get(self, **kwargs):
        return Resposta({})


def _gerente(paginas, falhar_all_drives=False):
    gerente = GoogleDriveManager.__new__(GoogleDriveManager)
    gerente.service = DriveFalso(paginas, falhar_all_drives)
    return gerente


class TestListarDrivePaginado(unittest.TestCase):
    def test_segue_next_page_token_ate_acabar(self):
        paginas = [
            {"files": [_arquivo(f"ARQ{i:03}.png", i) for i in range(100)],
             "nextPageToken": "1"},
            {"files": [_arquivo(nome, 100 + i) for i, nome in enumerate(
                ["ABCB.png", "ABEV.png", "ASAI.png", "BBAS3.png",
                 "INTB3.png", "ITUB4.png", "PETR4.png"])]},
        ]
        gerente = _gerente(paginas)
        arquivos = gerente._listar_drive("'pasta' in parents", page_size=100)
        self.assertEqual(len(arquivos), 107)
        nomes = [a["name"] for a in arquivos]
        for nome in ("ABCB.png", "ABEV.png", "ASAI.png", "BBAS3.png",
                     "INTB3.png", "ITUB4.png", "PETR4.png"):
            self.assertIn(nome, nomes)
        # Duas chamadas: primeira sem token, segunda com o token devolvido.
        self.assertEqual(len(gerente.service.chamadas), 2)
        self.assertIsNone(gerente.service.chamadas[0].get("pageToken"))
        self.assertEqual(gerente.service.chamadas[1].get("pageToken"), "1")
        # O token precisa ser pedido nos campos, senão a API não o devolve.
        self.assertIn("nextPageToken", gerente.service.chamadas[0]["fields"])

    def test_uma_pagina_sem_token_devolve_os_arquivos(self):
        arquivos_esperados = [_arquivo("A.png", 0), _arquivo("B.png", 1)]
        gerente = _gerente([{"files": arquivos_esperados}])
        arquivos = gerente._listar_drive("'pasta' in parents", page_size=100)
        self.assertEqual(arquivos, arquivos_esperados)
        self.assertEqual(len(gerente.service.chamadas), 1)

    def test_fallback_pessoal_tambem_pagina(self):
        paginas = [
            {"files": [_arquivo(f"ARQ{i:03}.png", i) for i in range(3)],
             "nextPageToken": "1"},
            {"files": [_arquivo("ULT.png", 3)]},
        ]
        gerente = _gerente(paginas, falhar_all_drives=True)
        arquivos = gerente._listar_drive("'pasta' in parents", page_size=100)
        self.assertEqual(len(arquivos), 4)
        self.assertEqual(arquivos[-1]["name"], "ULT.png")
        # O fallback pessoal também paginou (duas chamadas sem corpora).
        pessoais = [c for c in gerente.service.chamadas
                    if "corpora" not in c]
        self.assertEqual(len(pessoais), 2)
        self.assertIsNone(pessoais[0].get("pageToken"))
        self.assertEqual(pessoais[1].get("pageToken"), "1")


class TestListarLogosPastaPaginado(unittest.TestCase):
    def test_devolve_os_107_arquivos_da_pasta_acoes(self):
        # Caso real do item 77: 100 arquivos na página 1 e os 7 mais
        # antigos na página 2. Antes da correção, só 100 voltavam.
        pagina1 = [_arquivo(f"ARQ{i:03}.png", i) for i in range(100)]
        pagina2 = [_arquivo(nome, 100 + i) for i, nome in enumerate(
            ["ABCB.png", "ABEV.png", "ASAI.png", "BBAS3.png",
             "INTB3.png", "ITUB4.png", "PETR4.png"])]
        gerente = _gerente([
            {"files": pagina1, "nextPageToken": "1"},
            {"files": pagina2},
        ])
        with mock.patch.object(
            GoogleDriveManager, "_subpasta_logos", return_value="pasta-acoes"
        ):
            arquivos = gerente.listar_logos_pasta("acao")
        self.assertEqual(len(arquivos), 107)
        nomes = [a["name"] for a in arquivos]
        for nome in ("ABCB.png", "ABEV.png", "ASAI.png", "BBAS3.png",
                     "INTB3.png", "ITUB4.png", "PETR4.png"):
            self.assertIn(nome, nomes)


if __name__ == "__main__":
    unittest.main()

"""Testes da resolução de logos por RAIZ (item 74).

A logo é resolvida pela raiz B3 da empresa (PETR3/PETR4 -> PETR): uma única
busca no Drive por empresa e um único arquivo por empresa. O fluxo é o mesmo
do Telegram (Drive -> Logo.dev -> salva no Drive); a diferença é a chave.
Nenhum teste chama rede, Drive ou banco de verdade: tudo é mockado.
"""

import unittest
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline_dados.identidade_visual import raiz_ticker
from pipeline_dados.modelos_catalogo import CacheLogoTelegram
from pipeline_dados.repositorio_logos import RepositorioLogos
from services import logo_service


class TestRaizTicker(unittest.TestCase):
    def test_classes_da_mesma_empresa_tem_a_mesma_raiz(self):
        self.assertEqual(raiz_ticker("PETR3"), "PETR")
        self.assertEqual(raiz_ticker("PETR4"), "PETR")
        self.assertEqual(raiz_ticker("BBAS3"), "BBAS")
        self.assertEqual(raiz_ticker("BBAS4"), "BBAS")

    def test_raiz_com_dois_digitos(self):
        self.assertEqual(raiz_ticker("TAEE11"), "TAEE")
        self.assertEqual(raiz_ticker("B3SA3"), "B3SA")

    def test_sem_raiz_devolve_o_proprio_ticker(self):
        # A raiz é léxica; a exclusão de FII vive no resolver, não aqui.
        self.assertEqual(raiz_ticker("MXRF11"), "MXRF")
        self.assertEqual(raiz_ticker("PETR"), "PETR")
        self.assertEqual(raiz_ticker(""), "")


class GerenteDriveFalso:
    """Drive falso: buscar/salvar/tornar pública por raiz."""

    def __init__(self, arquivos=None):
        self.arquivos = dict(arquivos or {})
        self.buscas = []
        self.gravacoes = []
        self.publicadas = []

    def buscar_logo_catalogo(self, ticker, tipo=""):
        self.buscas.append((ticker, tipo))
        return self.arquivos.get(ticker)

    def salvar_logo_catalogo(self, ticker, conteudo_bytes, tipo="",
                             mime_type="image/png"):
        self.gravacoes.append((ticker, tipo, mime_type))
        arquivo = {"id": f"id-{ticker.lower()}", "name": f"{ticker}.png"}
        self.arquivos[ticker] = arquivo
        return arquivo

    def tornar_logo_publica(self, file_id):
        self.publicadas.append(file_id)
        return True


class _RepositorioFalso:
    def __init__(self):
        self.urls = []

    def registrar_url_origem(self, ticker, url):
        self.urls.append((ticker, url))
        return {"chave": ticker, "url_origem": url}


class TestResolverLogoRaiz(unittest.TestCase):
    def setUp(self):
        logo_service.limpar_cache_logos()
        self.repo = _RepositorioFalso()

    def _resolver(self, gerente, ticker, tipo=""):
        with mock.patch.object(
            logo_service, "_miniatura_drive_publica", return_value=True
        ), mock.patch.object(
            logo_service, "_registrar_catalogo_raiz", return_value="x"
        ), mock.patch.object(
            logo_service, "obter_repositorio_logos", return_value=self.repo
        ):
            return logo_service.resolver_logo_raiz(
                ticker, tipo, drive_manager=gerente
            )

    def test_drive_hit_pela_raiz_reutiliza_o_arquivo_existente(self):
        gerente = GerenteDriveFalso(
            {"PETR": {"id": "id-petr4", "name": "PETR4.png"}}
        )
        resultado = self._resolver(gerente, "PETR3")
        self.assertEqual(resultado["raiz"], "PETR")
        self.assertEqual(resultado["fonte"], "google_drive")
        self.assertEqual(
            resultado["logo_url"],
            "https://drive.google.com/thumbnail?id=id-petr4&sz=w200",
        )
        self.assertEqual(resultado["drive_file_id"], "id-petr4")
        # Uma única busca, pela raiz — nunca por PETR3 ou PETR4.
        self.assertEqual(gerente.buscas, [("PETR", "acao")])
        self.assertEqual(gerente.gravacoes, [])
        self.assertEqual(self.repo.urls, [("PETR", resultado["logo_url"])])

    def test_drive_miss_busca_no_logo_dev_e_salva_como_raiz(self):
        gerente = GerenteDriveFalso()
        with mock.patch.object(
            logo_service, "_obter_bytes_logo_dev",
            return_value=(b"bytes-falsos", "image/png"),
        ) as baixar:
            resultado = self._resolver(gerente, "PETR4")
        # O download do Logo.dev usa o ticker canônico (PETR4.SA).
        baixar.assert_called_once_with("PETR4")
        # O arquivo é salvo como a raiz (PETR.png).
        self.assertEqual(gerente.gravacoes, [("PETR", "acao", "image/png")])
        self.assertEqual(resultado["drive_file_id"], "id-petr")
        self.assertEqual(resultado["fonte"], "google_drive")

    def test_sem_drive_e_sem_logo_dev_volta_url_cdn(self):
        gerente = GerenteDriveFalso()
        with mock.patch.object(
            logo_service, "_obter_bytes_logo_dev", return_value=(None, None)
        ), mock.patch.object(
            logo_service, "_url_logo_dev",
            return_value="https://img.logo.dev/ticker/PETR4.SA?token=x",
        ):
            resultado = self._resolver(gerente, "PETR3")
        self.assertEqual(resultado["fonte"], "logo_dev")
        self.assertIn("PETR4.SA", resultado["logo_url"])
        self.assertIsNone(resultado["drive_file_id"])

    def test_fii_nunca_consulta_o_logo_dev(self):
        gerente = GerenteDriveFalso()
        with mock.patch.object(
            logo_service, "_obter_bytes_logo_dev",
            side_effect=AssertionError("FII não consulta Logo.dev"),
        ):
            resultado = self._resolver(gerente, "MXRF11", "fii")
        self.assertEqual(resultado["raiz"], "MXRF11")
        self.assertIsNone(resultado["logo_url"])
        self.assertIsNone(resultado["fonte"])
        self.assertEqual(gerente.gravacoes, [])

    def test_ticker_vazio_volta_sem_logo(self):
        gerente = GerenteDriveFalso()
        resultado = self._resolver(gerente, "")
        self.assertEqual(resultado["raiz"], "")
        self.assertIsNone(resultado["logo_url"])

    def test_segunda_chamada_usa_o_cache_em_memoria(self):
        gerente = GerenteDriveFalso(
            {"PETR": {"id": "id-petr4", "name": "PETR4.png"}}
        )
        primeiro = self._resolver(gerente, "PETR3")
        segundo = self._resolver(gerente, "PETR4")
        self.assertEqual(primeiro["logo_url"], segundo["logo_url"])
        self.assertEqual(segundo["fonte"], "cache")
        self.assertEqual(len(gerente.buscas), 1)


class _CatalogoFalso:
    def obter_empresa_id_por_ticker(self, ticker):
        return None

    def obter_tickers_da_empresa(self, empresa_id):
        return []


class TestRegistrarUrlOrigem(unittest.TestCase):
    def test_registra_a_url_pela_raiz(self):
        engine = create_engine("sqlite:///:memory:")
        CacheLogoTelegram.__table__.create(engine)
        fabrica = sessionmaker(bind=engine)
        try:
            repo = RepositorioLogos(
                session_factory=fabrica, catalogo=_CatalogoFalso()
            )
            dto = repo.registrar_url_origem(
                "PETR",
                "https://drive.google.com/thumbnail?id=id-petr&sz=w200",
            )
            self.assertEqual(dto.chave, "PETR")
            self.assertEqual(
                dto.url_origem,
                "https://drive.google.com/thumbnail?id=id-petr&sz=w200",
            )
            self.assertEqual(dto.status, "ativo")
            with fabrica() as sessao:
                linha = sessao.query(CacheLogoTelegram).one()
                self.assertEqual(linha.chave, "PETR")
                self.assertIsNone(linha.file_id)
        finally:
            engine.dispose()


class TestLimparUrlOrigem(unittest.TestCase):
    def _repo(self):
        engine = create_engine("sqlite:///:memory:")
        CacheLogoTelegram.__table__.create(engine)
        fabrica = sessionmaker(bind=engine)
        self.addCleanup(engine.dispose)
        return RepositorioLogos(
            session_factory=fabrica, catalogo=_CatalogoFalso()
        ), fabrica

    def test_limpa_url_que_confere_mantem_file_id_e_status(self):
        repo, fabrica = self._repo()
        repo.registrar_file_id(
            "ITUB4",
            "file-id-123",
            url_origem="https://drive.google.com/thumbnail?id=id-itub&sz=w200",
        )
        self.assertTrue(
            repo.limpar_url_origem(
                "ITUB4",
                somente_url=(
                    "https://drive.google.com/thumbnail?id=id-itub&sz=w200"
                ),
            )
        )
        with fabrica() as sessao:
            linha = sessao.query(CacheLogoTelegram).one()
            self.assertIsNone(linha.url_origem)
            # O bot não perde nada: file_id e status ficam como estavam.
            self.assertEqual(linha.file_id, "file-id-123")
            self.assertEqual(linha.status, "ativo")

    def test_nao_limpa_url_de_outra_origem(self):
        repo, fabrica = self._repo()
        repo.registrar_falha(
            "MXRF11",
            erro="falha no envio",
            url_origem="https://img.logo.dev/ticker/MXRF11.SA?token=x",
        )
        self.assertFalse(
            repo.limpar_url_origem(
                "MXRF11",
                somente_url=(
                    "https://drive.google.com/thumbnail?id=id-mxrf&sz=w200"
                ),
            )
        )
        with fabrica() as sessao:
            linha = sessao.query(CacheLogoTelegram).one()
            self.assertEqual(
                linha.url_origem,
                "https://img.logo.dev/ticker/MXRF11.SA?token=x",
            )

    def test_sem_linha_devolve_false_sem_criar_nada(self):
        repo, fabrica = self._repo()
        self.assertFalse(repo.limpar_url_origem("XXXX"))
        with fabrica() as sessao:
            self.assertEqual(sessao.query(CacheLogoTelegram).count(), 0)

    def test_limpa_url_da_raiz_criada_pela_sincronizacao(self):
        # O caso real do ITUB: a sincronização registrou a URL pela raiz.
        repo, fabrica = self._repo()
        dto = repo.registrar_url_origem(
            "ITUB",
            "https://drive.google.com/thumbnail?id=id-itub&sz=w200",
        )
        self.assertEqual(dto.chave, "ITUB")
        self.assertTrue(
            repo.limpar_url_origem(
                "ITUB",
                somente_url=(
                    "https://drive.google.com/thumbnail?id=id-itub&sz=w200"
                ),
            )
        )
        with fabrica() as sessao:
            linha = sessao.query(CacheLogoTelegram).one()
            self.assertEqual(linha.chave, "ITUB")
            self.assertIsNone(linha.url_origem)


class _ServicoDriveFalso:
    def __init__(self):
        self.chamadas = []

    def permissions(self):
        return self

    def create(self, fileId, body, supportsAllDrives=True):
        self.chamadas.append((fileId, body))
        return self

    def execute(self):
        return {"id": "perm-1"}


class TestTornarLogoPublica(unittest.TestCase):
    def test_torna_publica_para_qualquer_pessoa_com_o_link(self):
        from modules.GoogleDriveManager import GoogleDriveManager

        gerente = GoogleDriveManager.__new__(GoogleDriveManager)
        gerente.service = _ServicoDriveFalso()
        self.assertTrue(gerente.tornar_logo_publica("abc123"))
        self.assertEqual(
            gerente.service.chamadas,
            [("abc123", {"type": "anyone", "role": "reader"})],
        )

    def test_falha_retorna_false_sem_levantar(self):
        from modules.GoogleDriveManager import GoogleDriveManager

        class ServicoQuebrado:
            def permissions(self):
                raise RuntimeError("Drive fora do ar")

        gerente = GoogleDriveManager.__new__(GoogleDriveManager)
        gerente.service = ServicoQuebrado()
        self.assertFalse(gerente.tornar_logo_publica("abc123"))


class TestLogoApi(unittest.TestCase):
    def _app(self):
        from flask import Flask

        from services.logo_api import logo_api

        app = Flask(__name__)
        app.register_blueprint(logo_api)
        return app.test_client()

    def test_resolve_por_raiz(self):
        esperado = {
            "ticker": "PETR3",
            "raiz": "PETR",
            "fonte": "google_drive",
            "logo_url": "https://drive.google.com/thumbnail?id=x&sz=w200",
            "drive_file_id": "x",
        }
        with mock.patch(
            "services.logo_service.resolver_logo_raiz", return_value=esperado
        ):
            resposta = self._app().get("/api/v1/logos/PETR3?tipo=stock")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.get_json(), esperado)

    def test_falha_do_resolver_vira_logo_nula_sem_500(self):
        with mock.patch(
            "services.logo_service.resolver_logo_raiz",
            side_effect=RuntimeError("Drive fora do ar"),
        ):
            resposta = self._app().get("/api/v1/logos/PETR3")
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_json()
        self.assertIsNone(corpo["logo_url"])
        self.assertIsNone(corpo["fonte"])


if __name__ == "__main__":
    unittest.main()

"""Testes da sincronização automática das logos do Drive (item 76).

A pasta Ícones B3 no Drive é espelhada no catálogo
``carteira_api.logo_drive_catalog``: arquivos novos entram (pela raiz B3
para ações, pelo ticker cheio para FIIs), arquivos removidos do Drive saem
do catálogo. Como a carteira lê a VIEW ``carteira_api.logos`` — que nasce
de ``cache_logos_telegram`` e só serve linhas com ``url_origem`` — a
sincronização também registra a miniatura pública de cada logo verificada
nesse cache (e limpa a URL quando o arquivo sai do Drive). Nenhum teste
chama rede, Drive ou banco de verdade: tudo é mockado.
"""

import unittest
from unittest import mock

from modules.GoogleDriveManager import GoogleDriveManager
from services import sincronizacao_logos
from services.sincronizacao_logos import (
    SincronizacaoLogosError,
    calcular_diferenca,
    chave_catalogo,
    mapear_arquivos,
    sincronizar_logos,
)


class TestChaveCatalogo(unittest.TestCase):
    def test_acao_usa_a_raiz(self):
        self.assertEqual(chave_catalogo("ITUB4.png"), "ITUB")
        self.assertEqual(chave_catalogo("PETR4.png"), "PETR")
        self.assertEqual(chave_catalogo("PETR3.png"), "PETR")
        self.assertEqual(chave_catalogo("BBAS3.jpeg"), "BBAS")
        self.assertEqual(chave_catalogo("B3SA3.png"), "B3SA")
        self.assertEqual(chave_catalogo("TAEE11.png"), "TAEE")

    def test_arquivo_ja_pela_raiz(self):
        self.assertEqual(chave_catalogo("PETR.png"), "PETR")

    def test_minusculas_e_espacos(self):
        self.assertEqual(chave_catalogo("itub4.png"), "ITUB")
        self.assertEqual(chave_catalogo("  PETR4.PNG  "), "PETR")

    def test_fii_usa_o_ticker_cheio(self):
        self.assertEqual(chave_catalogo("MXRF11.png", eh_fii=True), "MXRF11")
        self.assertEqual(chave_catalogo("KNSC11.png", eh_fii=True), "KNSC11")

    def test_fii_na_pasta_de_acoes_cai_na_raiz(self):
        # A pasta decide a classe; um FII na pasta errada segue a regra dela.
        self.assertEqual(chave_catalogo("MXRF11.png", eh_fii=False), "MXRF")

    def test_nao_imagem_e_invalido(self):
        self.assertEqual(chave_catalogo("logo.txt"), "")
        self.assertEqual(chave_catalogo("README.md"), "")
        self.assertEqual(chave_catalogo("PETR4"), "")
        self.assertEqual(chave_catalogo(""), "")
        self.assertEqual(chave_catalogo(None), "")

    def test_base_invalida(self):
        self.assertEqual(chave_catalogo("AB.png"), "")
        self.assertEqual(chave_catalogo("12345.png"), "")
        self.assertEqual(chave_catalogo("TOOLONGTICKER99.png"), "")


class TestMapearArquivos(unittest.TestCase):
    def test_pasta_acoes_de_hoje(self):
        arquivos = [
            {"id": "id-bbas", "name": "BBAS3.png"},
            {"id": "id-intb", "name": "INTB3.png"},
            {"id": "id-itub", "name": "ITUB4.png"},
            {"id": "id-petr", "name": "PETR4.png"},
        ]
        mapa, colisoes = mapear_arquivos(arquivos, eh_fii=False)
        self.assertEqual(
            {chave: a["name"] for chave, a in mapa.items()},
            {
                "BBAS": "BBAS3.png",
                "INTB": "INTB3.png",
                "ITUB": "ITUB4.png",
                "PETR": "PETR4.png",
            },
        )
        self.assertEqual(colisoes, [])

    def test_colisao_de_classes_escolhe_a_canonica(self):
        arquivos = [
            {"id": "id-petr3", "name": "PETR3.png"},
            {"id": "id-petr4", "name": "PETR4.png"},
        ]
        mapa, colisoes = mapear_arquivos(arquivos, eh_fii=False)
        self.assertEqual(mapa["PETR"]["name"], "PETR4.png")
        self.assertEqual(len(colisoes), 1)
        self.assertEqual(colisoes[0]["arquivo"]["name"], "PETR3.png")
        self.assertEqual(colisoes[0]["escolhido"]["name"], "PETR4.png")

    def test_arquivo_pela_raiz_vence_a_colisao(self):
        arquivos = [
            {"id": "id-petr4", "name": "PETR4.png"},
            {"id": "id-petr", "name": "PETR.png"},
        ]
        mapa, colisoes = mapear_arquivos(arquivos, eh_fii=False)
        self.assertEqual(mapa["PETR"]["name"], "PETR.png")
        self.assertEqual(colisoes[0]["arquivo"]["name"], "PETR4.png")

    def test_pasta_fiis(self):
        arquivos = [
            {"id": "id-mxrf", "name": "MXRF11.png"},
            {"id": "id-knsc", "name": "KNSC11.png"},
            {"id": "id-txt", "name": "notas.txt"},
        ]
        mapa, colisoes = mapear_arquivos(arquivos, eh_fii=True)
        self.assertEqual(
            {chave: a["name"] for chave, a in mapa.items()},
            {"MXRF11": "MXRF11.png", "KNSC11": "KNSC11.png"},
        )
        self.assertEqual(colisoes, [])


class TestCalcularDiferenca(unittest.TestCase):
    def _observado(self, **chaves):
        return {
            chave: {
                "drive_file_id": file_id,
                "drive_file_name": f"{chave}.png",
                "verified_public": True,
            }
            for chave, file_id in chaves.items()
        }

    def test_catalogo_vazio_tudo_entra(self):
        para_upsert, para_remover = calcular_diferenca(
            self._observado(ITUB="id-itub", PETR="id-petr"), []
        )
        self.assertEqual(para_upsert, ["ITUB", "PETR"])
        self.assertEqual(para_remover, [])

    def test_tudo_igual_nada_muda(self):
        observado = self._observado(ITUB="id-itub")
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True}
        ]
        self.assertEqual(calcular_diferenca(observado, linhas), ([], []))

    def test_arquivo_trocado_atualiza(self):
        observado = self._observado(ITUB="id-novo")
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-antigo", "verified_public": True}
        ]
        self.assertEqual(
            calcular_diferenca(observado, linhas), (["ITUB"], [])
        )

    def test_verificado_mudou_atualiza(self):
        observado = self._observado(ITUB="id-itub")
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": False}
        ]
        self.assertEqual(
            calcular_diferenca(observado, linhas), (["ITUB"], [])
        )

    def test_arquivo_removido_do_drive_sai(self):
        observado = self._observado(ITUB="id-itub")
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "XXXX", "drive_file_id": "id-xxxx", "verified_public": True},
        ]
        self.assertEqual(
            calcular_diferenca(observado, linhas), ([], ["XXXX"])
        )

    def test_linha_antiga_por_ticker_sobrevive_enquanto_o_arquivo_existe(self):
        # A PR #151 disse que as linhas antigas por ticker não são tocadas:
        # PETR4 sobrevive porque o arquivo PETR4.png continua no Drive.
        observado = self._observado(PETR="id-petr")
        linhas = [
            {"ticker": "PETR4", "drive_file_id": "id-petr", "verified_public": False}
        ]
        self.assertEqual(calcular_diferenca(observado, linhas), (["PETR"], []))


class _RegistroFalso:
    """Linha falsa do cache do Telegram (url_origem/status)."""

    def __init__(self, url_origem=None, status="ativo"):
        self.url_origem = url_origem
        self.status = status


class _RepositorioCacheFalso:
    """Cache falso do Telegram: guarda url_origem/status por chave."""

    def __init__(self, registros=None, falhar_leitura=False,
                 falhar_escrita=False):
        self.registros = {
            chave: _RegistroFalso(**valor)
            for chave, valor in (registros or {}).items()
        }
        self.registrados = []
        self.limpos = []
        self.falhar_leitura = falhar_leitura
        self.falhar_escrita = falhar_escrita

    def obter_registro(self, chave):
        if self.falhar_leitura:
            raise RuntimeError("cache indisponível")
        return self.registros.get(chave)

    def registrar_url_origem(self, chave, url):
        if self.falhar_escrita:
            raise RuntimeError("cache indisponível")
        self.registrados.append((chave, url))
        registro = self.registros.get(chave)
        if registro is None:
            registro = _RegistroFalso()
            self.registros[chave] = registro
        registro.url_origem = url
        registro.status = "ativo"
        return registro

    def limpar_url_origem(self, chave, somente_url=None):
        if self.falhar_escrita:
            raise RuntimeError("cache indisponível")
        self.limpos.append((chave, somente_url))
        registro = self.registros.get(chave)
        if registro is None or not registro.url_origem:
            return False
        if somente_url is not None and registro.url_origem != somente_url:
            return False
        registro.url_origem = None
        return True


class _GerenteDriveFalso:
    """Drive falso: lista pastas e registra chamadas de tornar pública."""

    def __init__(self, acoes=None, fiis=None, etfs=None, bdrs=None,
                 falhar=False, ausentes=None):
        self.arquivos = {
            "acao": list(acoes or []),
            "fii": list(fiis or []),
            "etf": list(etfs or []),
            "bdr": list(bdrs or []),
        }
        self.publicadas = []
        self.falhar = falhar
        self.ausentes = set(ausentes or [])

    def listar_logos_pasta(self, tipo):
        if self.falhar:
            raise RuntimeError("Drive indisponível")
        if tipo in self.ausentes:
            raise ValueError(
                f"Subpasta de logos não encontrada (tipo={tipo!r})"
            )
        return list(self.arquivos.get(tipo, []))

    def tornar_logo_publica(self, file_id):
        self.publicadas.append(file_id)
        return True


class _ResultadoFalso:
    def __init__(self, linhas=None):
        self.linhas = list(linhas or [])

    def mappings(self):
        return self

    def all(self):
        return [dict(linha) for linha in self.linhas]


class _SessaoFalsa:
    """Sessão falsa: registra o SQL executado; SELECT devolve linhas fixas."""

    def __init__(self, linhas=None):
        self.linhas = list(linhas or [])
        self.executados = []
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, stmt, params=None):
        self.executados.append((str(stmt), dict(params or {})))
        return _ResultadoFalso(self.linhas)

    def commit(self):
        self.commits += 1


class _FabricaFalsa:
    def __init__(self, linhas=None):
        self.sessao = _SessaoFalsa(linhas)

    def __call__(self):
        return self.sessao


def _sql_executados(sessao, trecho):
    return [
        params
        for sql, params in sessao.executados
        if trecho in sql
    ]


class TestSincronizarLogos(unittest.TestCase):
    def setUp(self):
        self.arquivos_acoes = [
            {"id": "id-bbas", "name": "BBAS3.png"},
            {"id": "id-intb", "name": "INTB3.png"},
            {"id": "id-itub", "name": "ITUB4.png"},
            {"id": "id-petr", "name": "PETR4.png"},
        ]
        # Estado real do catálogo em 09/12/2026: 3 linhas antigas por
        # ticker, todas verified_public=False.
        self.linhas_legado = [
            {
                "ticker": "BBAS3",
                "drive_file_id": "id-bbas",
                "verified_public": False,
            },
            {
                "ticker": "INTB3",
                "drive_file_id": "id-intb",
                "verified_public": False,
            },
            {
                "ticker": "PETR4",
                "drive_file_id": "id-petr",
                "verified_public": False,
            },
        ]

    def _sincronizar(self, gerente, fabrica, repositorio=None, **kwargs):
        if repositorio is None:
            repositorio = _RepositorioCacheFalso()
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=True
        ):
            with mock.patch.object(
                sincronizacao_logos,
                "RepositorioLogos",
                lambda session_factory: repositorio,
            ):
                return sincronizar_logos(gerente, fabrica, **kwargs)

    def test_primeira_execucao_registra_as_raizes_e_mantem_o_legado(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(self.linhas_legado)
        repositorio = _RepositorioCacheFalso()
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(
            resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(resumo["atualizados"], [])
        self.assertEqual(resumo["removidos"], [])
        self.assertEqual(resumo["inalterados"], 0)
        self.assertEqual(fabrica.sessao.commits, 1)
        upserts = _sql_executados(fabrica.sessao, "INSERT INTO carteira_api")
        self.assertEqual(len(upserts), 4)
        itub = next(p for p in upserts if p["ticker"] == "ITUB")
        self.assertEqual(itub["file_id"], "id-itub")
        self.assertEqual(itub["nome"], "ITUB4.png")
        self.assertTrue(itub["verificado"])
        self.assertIn("thumbnail", itub["public_url"])
        self.assertEqual(
            _sql_executados(fabrica.sessao, "DELETE FROM carteira_api"), []
        )
        # A URL pública também vai para o cache do Telegram: é ele que
        # alimenta a view `logos` lida pela carteira.
        self.assertEqual(
            resumo["cache_atualizado"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(resumo["cache_limpo"], [])
        self.assertEqual(resumo["erros"], [])
        self.assertEqual(
            repositorio.registrados,
            [
                (
                    "BBAS",
                    "https://drive.google.com/thumbnail?id=id-bbas&sz=w200",
                ),
                (
                    "INTB",
                    "https://drive.google.com/thumbnail?id=id-intb&sz=w200",
                ),
                (
                    "ITUB",
                    "https://drive.google.com/thumbnail?id=id-itub&sz=w200",
                ),
                (
                    "PETR",
                    "https://drive.google.com/thumbnail?id=id-petr&sz=w200",
                ),
            ],
        )

    def test_segunda_execucao_nao_reescreve_nada(self):
        linhas = [
            {"ticker": "BBAS", "drive_file_id": "id-bbas", "verified_public": True},
            {"ticker": "INTB", "drive_file_id": "id-intb", "verified_public": True},
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "PETR", "drive_file_id": "id-petr", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(linhas)
        # Cache já com as URLs certas e ativas: nada para registrar de novo.
        repositorio = _RepositorioCacheFalso(
            registros={
                chave: {
                    "url_origem": (
                        "https://drive.google.com/thumbnail?id="
                        f"id-{chave.lower()}&sz=w200"
                    ),
                    "status": "ativo",
                }
                for chave in ("BBAS", "INTB", "ITUB", "PETR")
            }
        )
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(resumo["adicionados"], [])
        self.assertEqual(resumo["atualizados"], [])
        self.assertEqual(resumo["removidos"], [])
        self.assertEqual(resumo["inalterados"], 4)
        self.assertEqual(
            _sql_executados(fabrica.sessao, "INSERT INTO carteira_api"), []
        )
        self.assertEqual(
            _sql_executados(fabrica.sessao, "DELETE FROM carteira_api"), []
        )
        self.assertEqual(resumo["cache_atualizado"], [])
        self.assertEqual(resumo["cache_limpo"], [])
        self.assertEqual(repositorio.registrados, [])
        self.assertEqual(repositorio.limpos, [])

    def test_arquivo_removido_do_drive_e_removido_do_catalogo(self):
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "XXXX", "drive_file_id": "id-xxxx", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(linhas)
        repositorio = _RepositorioCacheFalso(
            registros={
                "XXXX": {
                    "url_origem": (
                        "https://drive.google.com/thumbnail?id=id-xxxx"
                        "&sz=w200"
                    ),
                    "status": "ativo",
                }
            }
        )
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(resumo["removidos"], ["XXXX"])
        deletes = _sql_executados(fabrica.sessao, "DELETE FROM carteira_api")
        self.assertEqual(deletes, [{"ticker": "XXXX"}])
        # A URL do arquivo removido sai do cache junto com a linha.
        self.assertEqual(resumo["cache_limpo"], ["XXXX"])
        self.assertIsNone(repositorio.registros["XXXX"].url_origem)

    def test_dry_run_nao_escreve(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(self.linhas_legado)
        repositorio = _RepositorioCacheFalso()
        resumo = self._sincronizar(
            gerente, fabrica, repositorio=repositorio, dry_run=True
        )
        self.assertEqual(resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"])
        self.assertEqual(fabrica.sessao.commits, 0)
        self.assertEqual(
            _sql_executados(fabrica.sessao, "INSERT INTO carteira_api"), []
        )
        self.assertEqual(
            _sql_executados(fabrica.sessao, "DELETE FROM carteira_api"), []
        )
        # Mostra o que mudaria no cache, sem escrever nele.
        self.assertEqual(
            resumo["cache_atualizado"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(repositorio.registrados, [])
        self.assertEqual(repositorio.limpos, [])

    def test_falha_na_listagem_aborta_sem_escrever(self):
        gerente = _GerenteDriveFalso(falhar=True)
        fabrica = _FabricaFalsa(self.linhas_legado)
        with self.assertRaises(SincronizacaoLogosError):
            self._sincronizar(gerente, fabrica)
        self.assertEqual(fabrica.sessao.executados, [])
        self.assertEqual(fabrica.sessao.commits, 0)

    def test_miniatura_nao_publica_tenta_tornar_publica(self):
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}]
        )
        fabrica = _FabricaFalsa([])
        chamadas = {"n": 0}

        def _miniatura_falsa(file_id, timeout=3):
            chamadas["n"] += 1
            return chamadas["n"] >= 2

        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", side_effect=_miniatura_falsa
        ):
            with mock.patch.object(
                sincronizacao_logos,
                "RepositorioLogos",
                lambda session_factory: _RepositorioCacheFalso(),
            ):
                resumo = sincronizar_logos(gerente, fabrica)
        self.assertEqual(gerente.publicadas, ["id-itub"])
        self.assertEqual(resumo["adicionados"], ["ITUB"])
        upserts = _sql_executados(fabrica.sessao, "INSERT INTO carteira_api")
        self.assertTrue(upserts[0]["verificado"])
        # Depois de tornar pública, a URL também vai para o cache.
        self.assertEqual(resumo["cache_atualizado"], ["ITUB"])

    def test_miniatura_que_continua_privada_entra_como_nao_verificada(self):
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}]
        )
        fabrica = _FabricaFalsa([])
        repositorio = _RepositorioCacheFalso()
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=False
        ):
            with mock.patch.object(
                _GerenteDriveFalso, "tornar_logo_publica", return_value=False
            ):
                with mock.patch.object(
                    sincronizacao_logos,
                    "RepositorioLogos",
                    lambda session_factory: repositorio,
                ):
                    resumo = sincronizar_logos(gerente, fabrica)
        self.assertEqual(resumo["adicionados"], ["ITUB"])
        upserts = _sql_executados(fabrica.sessao, "INSERT INTO carteira_api")
        self.assertFalse(upserts[0]["verificado"])
        self.assertIsNone(upserts[0]["public_url"])
        # Sem miniatura pública, nada vai para o cache: o endpoint tenta
        # de novo na próxima abertura do ativo.
        self.assertEqual(resumo["cache_atualizado"], [])
        self.assertEqual(repositorio.registrados, [])


class TestSincronizarEtfsBdrs(unittest.TestCase):
    """ETFs e BDRs: subpastas próprias, chave pelo ticker cheio."""

    def _sincronizar(self, gerente, fabrica, repositorio=None, **kwargs):
        if repositorio is None:
            repositorio = _RepositorioCacheFalso()
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=True
        ):
            with mock.patch.object(
                sincronizacao_logos,
                "RepositorioLogos",
                lambda session_factory: repositorio,
            ):
                return sincronizar_logos(gerente, fabrica, **kwargs)

    def test_pastas_etf_bdr_mapeiam_pelo_ticker_cheio(self):
        gerente = _GerenteDriveFalso(
            etfs=[{"id": "id-bova", "name": "BOVA11.png"}],
            bdrs=[{"id": "id-aapl", "name": "AAPL34.png"}],
        )
        fabrica = _FabricaFalsa([])
        resumo = self._sincronizar(gerente, fabrica)
        self.assertEqual(resumo["adicionados"], ["AAPL34", "BOVA11"])
        self.assertEqual(resumo["removidos"], [])
        self.assertEqual(
            resumo["cache_atualizado"], ["AAPL34", "BOVA11"]
        )

    def test_pastas_etf_bdr_ausentes_nao_abortam(self):
        # As pastas novas só existem depois do primeiro backfill: a
        # ausência delas significa "ainda não há logos dessa classe".
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}],
            ausentes={"etf", "bdr"},
        )
        fabrica = _FabricaFalsa([])
        resumo = self._sincronizar(gerente, fabrica)
        self.assertEqual(resumo["adicionados"], ["ITUB"])

    def test_pasta_acoes_ausente_continua_abortando(self):
        gerente = _GerenteDriveFalso(ausentes={"acao"})
        fabrica = _FabricaFalsa([])
        with self.assertRaises(SincronizacaoLogosError):
            self._sincronizar(gerente, fabrica)
        self.assertEqual(fabrica.sessao.executados, [])


class TestSincronizarCacheLogos(unittest.TestCase):
    def setUp(self):
        self.arquivos_acoes = [
            {"id": "id-bbas", "name": "BBAS3.png"},
            {"id": "id-intb", "name": "INTB3.png"},
            {"id": "id-itub", "name": "ITUB4.png"},
            {"id": "id-petr", "name": "PETR4.png"},
        ]

    def _sincronizar(self, gerente, fabrica, repositorio=None, **kwargs):
        if repositorio is None:
            repositorio = _RepositorioCacheFalso()
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=True
        ):
            with mock.patch.object(
                sincronizacao_logos,
                "RepositorioLogos",
                lambda session_factory: repositorio,
            ):
                return sincronizar_logos(gerente, fabrica, **kwargs)

    @staticmethod
    def _miniatura(file_id):
        return (
            "https://drive.google.com/thumbnail?id="
            f"{file_id}&sz=w200"
        )

    def test_url_trocada_atualiza_cache_mesmo_sem_diff_no_catalogo(self):
        # O catálogo já está certo; só a URL guardada no cache é antiga.
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}]
        )
        fabrica = _FabricaFalsa(linhas)
        repositorio = _RepositorioCacheFalso(
            registros={
                "ITUB": {
                    "url_origem": self._miniatura("id-antigo"),
                    "status": "ativo",
                }
            }
        )
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(resumo["atualizados"], [])
        self.assertEqual(resumo["cache_atualizado"], ["ITUB"])
        self.assertEqual(
            repositorio.registrados,
            [("ITUB", self._miniatura("id-itub"))],
        )

    def test_cache_negativo_com_url_valida_vira_ativo(self):
        # A URL já é a certa, mas o status ficou negativo (falha antiga do
        # bot): a view não serviria a linha sem o registro de novo.
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}]
        )
        fabrica = _FabricaFalsa(linhas)
        repositorio = _RepositorioCacheFalso(
            registros={
                "ITUB": {
                    "url_origem": self._miniatura("id-itub"),
                    "status": "negativo",
                }
            }
        )
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(resumo["cache_atualizado"], ["ITUB"])
        self.assertEqual(
            repositorio.registros["ITUB"].status, "ativo"
        )

    def test_remocao_nao_limpa_url_de_outra_origem(self):
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "XXXX", "drive_file_id": "id-xxxx", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(linhas)
        url_logo_dev = "https://img.logo.dev/ticker/XXXX.SA?token=x"
        repositorio = _RepositorioCacheFalso(
            registros={
                "XXXX": {"url_origem": url_logo_dev, "status": "negativo"}
            }
        )
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(resumo["removidos"], ["XXXX"])
        self.assertEqual(resumo["cache_limpo"], [])
        self.assertEqual(
            repositorio.registros["XXXX"].url_origem, url_logo_dev
        )
        self.assertEqual(
            repositorio.limpos,
            [("XXXX", self._miniatura("id-xxxx"))],
        )

    def test_falha_na_leitura_do_cache_nao_derruba_a_sincronizacao(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa([])
        repositorio = _RepositorioCacheFalso(falhar_leitura=True)
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(
            resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(fabrica.sessao.commits, 1)
        self.assertEqual(resumo["cache_atualizado"], [])
        self.assertEqual(len(resumo["erros"]), 4)
        for chave in ("BBAS", "INTB", "ITUB", "PETR"):
            self.assertTrue(
                any(chave in erro for erro in resumo["erros"]),
                f"sem erro registrado para {chave}",
            )

    def test_falha_na_escrita_do_cache_e_registrada_sem_derrubar(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa([])
        repositorio = _RepositorioCacheFalso(falhar_escrita=True)
        resumo = self._sincronizar(gerente, fabrica, repositorio=repositorio)
        self.assertEqual(
            resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(fabrica.sessao.commits, 1)
        self.assertEqual(resumo["cache_atualizado"], [])
        self.assertEqual(len(resumo["erros"]), 4)

    def test_cache_indisponivel_nao_derruba_a_sincronizacao(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa([])
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=True
        ):
            with mock.patch.object(
                sincronizacao_logos,
                "RepositorioLogos",
                side_effect=RuntimeError("banco fora do ar"),
            ):
                resumo = sincronizar_logos(gerente, fabrica)
        self.assertEqual(
            resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"]
        )
        self.assertEqual(fabrica.sessao.commits, 1)
        self.assertEqual(resumo["cache_atualizado"], [])
        self.assertEqual(len(resumo["erros"]), 1)
        self.assertIn("cache de logos indisponível", resumo["erros"][0])


class TestListarLogosPasta(unittest.TestCase):
    def _gerente(self):
        return GoogleDriveManager.__new__(GoogleDriveManager)

    def test_lista_arquivos_com_atalho_resolvido(self):
        gerente = self._gerente()
        itens = [
            {"id": "id-a", "name": "ITUB4.png", "mimeType": "image/png"},
            {
                "id": "id-atalho",
                "name": "PETR4.png",
                "mimeType": "application/vnd.google-apps.shortcut",
            },
        ]
        resolvido = {"id": "id-petr", "name": "PETR4.png", "mimeType": "image/png"}
        gerente._subpasta_logos = lambda tipo, criar=False: "pasta-acoes"
        gerente._listar_drive = lambda query, page_size=10: list(itens)
        gerente._resolver_item_logo = lambda item: (
            resolvido if item["id"] == "id-atalho" else item
        )
        arquivos = gerente.listar_logos_pasta("acao")
        self.assertEqual(
            [(a["id"], a["name"]) for a in arquivos],
            [("id-a", "ITUB4.png"), ("id-petr", "PETR4.png")],
        )

    def test_pasta_inexistente_aborta_em_vez_de_parecer_vazia(self):
        gerente = self._gerente()
        gerente._subpasta_logos = lambda tipo, criar=False: None
        with self.assertRaises(ValueError):
            gerente.listar_logos_pasta("acao")


if __name__ == "__main__":
    unittest.main()

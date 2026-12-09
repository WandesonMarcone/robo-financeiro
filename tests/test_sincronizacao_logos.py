"""Testes da sincronização automática das logos do Drive (item 76).

A pasta Ícones B3 no Drive é espelhada no catálogo
``carteira_api.logo_drive_catalog``: arquivos novos entram (pela raiz B3
para ações, pelo ticker cheio para FIIs), arquivos removidos do Drive saem
do catálogo. Nenhum teste chama rede, Drive ou banco de verdade: tudo é
mockado.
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


class _GerenteDriveFalso:
    """Drive falso: lista pastas e registra chamadas de tornar pública."""

    def __init__(self, acoes=None, fiis=None, falhar=False):
        self.arquivos = {"acao": list(acoes or []), "fii": list(fiis or [])}
        self.publicadas = []
        self.falhar = falhar

    def listar_logos_pasta(self, tipo):
        if self.falhar:
            raise RuntimeError("Drive indisponível")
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

    def _sincronizar(self, gerente, fabrica, **kwargs):
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=True
        ):
            return sincronizar_logos(gerente, fabrica, **kwargs)

    def test_primeira_execucao_registra_as_raizes_e_mantem_o_legado(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(self.linhas_legado)
        resumo = self._sincronizar(gerente, fabrica)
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

    def test_segunda_execucao_nao_reescreve_nada(self):
        linhas = [
            {"ticker": "BBAS", "drive_file_id": "id-bbas", "verified_public": True},
            {"ticker": "INTB", "drive_file_id": "id-intb", "verified_public": True},
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "PETR", "drive_file_id": "id-petr", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(linhas)
        resumo = self._sincronizar(gerente, fabrica)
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

    def test_arquivo_removido_do_drive_e_removido_do_catalogo(self):
        linhas = [
            {"ticker": "ITUB", "drive_file_id": "id-itub", "verified_public": True},
            {"ticker": "XXXX", "drive_file_id": "id-xxxx", "verified_public": True},
        ]
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(linhas)
        resumo = self._sincronizar(gerente, fabrica)
        self.assertEqual(resumo["removidos"], ["XXXX"])
        deletes = _sql_executados(fabrica.sessao, "DELETE FROM carteira_api")
        self.assertEqual(deletes, [{"ticker": "XXXX"}])

    def test_dry_run_nao_escreve(self):
        gerente = _GerenteDriveFalso(acoes=self.arquivos_acoes)
        fabrica = _FabricaFalsa(self.linhas_legado)
        resumo = self._sincronizar(gerente, fabrica, dry_run=True)
        self.assertEqual(resumo["adicionados"], ["BBAS", "INTB", "ITUB", "PETR"])
        self.assertEqual(fabrica.sessao.commits, 0)
        self.assertEqual(
            _sql_executados(fabrica.sessao, "INSERT INTO carteira_api"), []
        )
        self.assertEqual(
            _sql_executados(fabrica.sessao, "DELETE FROM carteira_api"), []
        )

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
            resumo = sincronizar_logos(gerente, fabrica)
        self.assertEqual(gerente.publicadas, ["id-itub"])
        self.assertEqual(resumo["adicionados"], ["ITUB"])
        upserts = _sql_executados(fabrica.sessao, "INSERT INTO carteira_api")
        self.assertTrue(upserts[0]["verificado"])

    def test_miniatura_que_continua_privada_entra_como_nao_verificada(self):
        gerente = _GerenteDriveFalso(
            acoes=[{"id": "id-itub", "name": "ITUB4.png"}]
        )
        fabrica = _FabricaFalsa([])
        with mock.patch.object(
            sincronizacao_logos, "_miniatura_publica", return_value=False
        ):
            with mock.patch.object(
                _GerenteDriveFalso, "tornar_logo_publica", return_value=False
            ):
                resumo = sincronizar_logos(gerente, fabrica)
        self.assertEqual(resumo["adicionados"], ["ITUB"])
        upserts = _sql_executados(fabrica.sessao, "INSERT INTO carteira_api")
        self.assertFalse(upserts[0]["verificado"])
        self.assertIsNone(upserts[0]["public_url"])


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

"""Testes do backfill das logos de todas as classes (item 76).

O backfill busca as logos de ações (por raiz), FIIs, ETFs e BDRs (por
ticker cheio) na CDN do Logo.dev, salva na pasta Ícones B3 do Drive e
deixa a sincronização registrar tudo no catálogo e no cache. Nenhum teste
chama rede, Drive ou banco de verdade: tudo é mockado. O token do
Logo.dev nunca aparece em resumo, log ou falha.
"""

import json
import unittest
from unittest import mock

from services import backfill_logos
from services.backfill_logos import (
    BackfillLogosError,
    baixar_logo,
    carregar_catalogo_verificado,
    carregar_universo,
    chave_logo,
    escolher_representante,
    executar_backfill,
    extrair_token_url_logo_dev,
    resolver_token,
    url_logo_dev,
    url_sem_token,
)


class TestChaveERepresentante(unittest.TestCase):
    def test_acao_usa_a_raiz(self):
        self.assertEqual(chave_logo("acao", "PETR4"), "PETR")
        self.assertEqual(chave_logo("acao", "VALE3"), "VALE")
        self.assertEqual(chave_logo("acao", "B3SA3"), "B3SA")

    def test_fii_etf_bdr_usam_o_ticker_cheio(self):
        self.assertEqual(chave_logo("fii", "MXRF11"), "MXRF11")
        self.assertEqual(chave_logo("etf", "BOVA11"), "BOVA11")
        self.assertEqual(chave_logo("bdr", "AAPL34"), "AAPL34")

    def test_representante_prefere_classe_4_depois_3(self):
        self.assertEqual(
            escolher_representante(["PETR3", "PETR4"]), "PETR4"
        )
        self.assertEqual(escolher_representante(["VALE3"]), "VALE3")
        self.assertEqual(
            escolher_representante(["ITSA11", "ITSA3", "ITSA4"]), "ITSA4"
        )

    def test_representante_sem_classe_4_ou_3_e_alfabetico(self):
        self.assertEqual(escolher_representante(["B3SA3"]), "B3SA3")
        self.assertEqual(escolher_representante([]), "")


class TestUrlLogoDev(unittest.TestCase):
    def test_formato_exato_do_endpoint(self):
        self.assertEqual(
            url_logo_dev("PETR4", "pk_teste"),
            "https://img.logo.dev/ticker/PETR4.SA"
            "?token=pk_teste&size=200&format=png&fallback=404",
        )

    def test_monograma_e_a_mesma_url_sem_fallback_404(self):
        url = url_logo_dev("MXRF11", "pk_teste", monograma=True)
        self.assertEqual(
            url,
            "https://img.logo.dev/ticker/MXRF11.SA"
            "?token=pk_teste&size=200&format=png",
        )
        self.assertNotIn("fallback", url)

    def test_url_sem_token_tira_a_querystring(self):
        self.assertEqual(
            url_sem_token(
                "https://img.logo.dev/ticker/PETR4.SA?token=pk_teste&size=200"
            ),
            "https://img.logo.dev/ticker/PETR4.SA",
        )


class TestExtrairToken(unittest.TestCase):
    def test_extrai_pk_de_url_do_neon(self):
        self.assertEqual(
            extrair_token_url_logo_dev(
                "https://img.logo.dev/ticker:ALZR11.SA"
                "?token=pk_abc123&size=200&format=png"
            ),
            "pk_abc123",
        )

    def test_aceita_sk_de_url_do_neon_e_rejeita_outras_origens(self):
        self.assertEqual(
            extrair_token_url_logo_dev(
                "https://img.logo.dev/ticker/PETR4.SA?token=sk_abc123"
            ),
            "sk_abc123",
        )
        self.assertIsNone(
            extrair_token_url_logo_dev(
                "https://drive.google.com/thumbnail?id=x&token=pk_abc123"
            )
        )
        self.assertIsNone(extrair_token_url_logo_dev(""))
        self.assertIsNone(extrair_token_url_logo_dev(None))


class _ResultadoFalso:
    def __init__(self, linhas=None):
        self.linhas = list(linhas or [])

    def mappings(self):
        return self

    def all(self):
        return [dict(linha) for linha in self.linhas]


class _SessaoFalsa:
    """Sessão falsa: devolve linhas por trecho do SQL."""

    def __init__(self, tabelas=None):
        self.tabelas = dict(tabelas or {})
        self.executados = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.executados.append(sql)
        for trecho, linhas in self.tabelas.items():
            if trecho in sql:
                return _ResultadoFalso(linhas)
        return _ResultadoFalso([])

    def commit(self):
        pass


class _FabricaFalsa:
    def __init__(self, tabelas=None):
        self.sessao = _SessaoFalsa(tabelas)

    def __call__(self):
        return self.sessao


def _tabelas_padrao(**extras):
    tabelas = {
        "FROM ativos WHERE tipo = 'ACAO'": [
            {"ticker": "PETR3"},
            {"ticker": "PETR4"},
            {"ticker": "VALE3"},
            {"ticker": "ITUB4"},
        ],
        "FROM ativos WHERE tipo = 'FII'": [
            {"ticker": "MXRF11"},
            {"ticker": "KNSC11"},
        ],
        "instrumentos_internacionais": [
            {"ticker": "BOVA11", "tipo": "ETF"},
            {"ticker": "AAPL34", "tipo": "BDR"},
        ],
        "cache_logos_telegram": [
            {
                "url_origem": (
                    "https://img.logo.dev/ticker:ALZR11.SA"
                    "?token=pk_teste&size=200&format=png"
                )
            }
        ],
        "logo_drive_catalog": [
            {"ticker": "ITUB"},
            {"ticker": "BBAS"},
        ],
    }
    tabelas.update(extras)
    return tabelas


class TestResolverToken(unittest.TestCase):
    def test_neon_tem_prioridade_sobre_o_ambiente(self):
        fabrica = _FabricaFalsa(_tabelas_padrao())
        with mock.patch.dict("os.environ", {"LOGO_DEV_TOKEN": "pk_ambiente"}):
            self.assertEqual(resolver_token(fabrica), "pk_teste")

    def test_ambiente_como_fallback(self):
        tabelas = _tabelas_padrao()
        tabelas["cache_logos_telegram"] = []
        fabrica = _FabricaFalsa(tabelas)
        with mock.patch.dict("os.environ", {"LOGO_DEV_TOKEN": "pk_ambiente"}):
            self.assertEqual(resolver_token(fabrica), "pk_ambiente")

    def test_sem_neon_nem_ambiente(self):
        tabelas = _tabelas_padrao()
        tabelas["cache_logos_telegram"] = []
        fabrica = _FabricaFalsa(tabelas)
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(resolver_token(fabrica))

    def test_sk_no_ambiente_vale(self):
        tabelas = _tabelas_padrao()
        tabelas["cache_logos_telegram"] = []
        fabrica = _FabricaFalsa(tabelas)
        with mock.patch.dict("os.environ", {"LOGO_DEV_TOKEN": "sk_abc"}):
            self.assertEqual(resolver_token(fabrica), "sk_abc")


class TestBaixarLogo(unittest.TestCase):
    def test_200_png_valido(self):
        conteudo = b"\x89PNG\r\n\x1a\n" + b"0" * 20

        def get(url, **kwargs):
            return mock.Mock(
                status_code=200,
                content=conteudo,
                headers={"Content-Type": "image/png"},
            )

        self.assertEqual(
            baixar_logo("https://img.logo.dev/ticker/PETR4.SA", get=get),
            (conteudo, "image/png", 200),
        )

    def test_404_sem_logo(self):
        def get(url, **kwargs):
            return mock.Mock(status_code=404, content=b"", headers={})

        self.assertEqual(
            baixar_logo("https://img.logo.dev/ticker/XXXX.SA", get=get),
            (None, None, "Logo.dev HTTP 404"),
        )

    def test_conteudo_nao_imagem(self):
        def get(url, **kwargs):
            return mock.Mock(
                status_code=200,
                content=b"<html>nao e imagem........</html>",
                headers={"Content-Type": "text/html"},
            )

        self.assertEqual(
            baixar_logo("https://img.logo.dev/ticker/XXXX.SA", get=get),
            (None, None, "conteúdo não-imagem"),
        )

    def test_rede_indisponivel(self):
        import requests

        def get(url, **kwargs):
            raise requests.ConnectionError("sem rede")

        self.assertEqual(
            baixar_logo("https://img.logo.dev/ticker/XXXX.SA", get=get),
            (None, None, "rede indisponível"),
        )


class TestCarregarUniverso(unittest.TestCase):
    def test_agrupa_acoes_por_raiz_com_representante(self):
        fabrica = _FabricaFalsa(_tabelas_padrao())
        universo, invalidos = carregar_universo(fabrica)
        self.assertEqual(
            universo["acao"],
            [("ITUB", "ITUB4"), ("PETR", "PETR4"), ("VALE", "VALE3")],
        )
        self.assertEqual(universo["fii"], [("KNSC11", "KNSC11"), ("MXRF11", "MXRF11")])
        self.assertEqual(universo["etf"], [("BOVA11", "BOVA11")])
        self.assertEqual(universo["bdr"], [("AAPL34", "AAPL34")])
        self.assertEqual(invalidos, [])

    def test_classe_filtrada(self):
        fabrica = _FabricaFalsa(_tabelas_padrao())
        universo, _ = carregar_universo(fabrica, classes=("fii",))
        self.assertEqual(list(universo), ["fii"])

    def test_ticker_invalido_vai_para_invalidos(self):
        tabelas = _tabelas_padrao()
        tabelas["FROM ativos WHERE tipo = 'FII'"] = [
            {"ticker": "MXRF11"},
            {"ticker": "TOOLONGTICKER99"},
        ]
        fabrica = _FabricaFalsa(tabelas)
        universo, invalidos = carregar_universo(fabrica, classes=("fii",))
        self.assertEqual(universo["fii"], [("MXRF11", "MXRF11")])
        self.assertEqual(
            invalidos, [("fii", "TOOLONGTICKER99", "ticker inválido")]
        )

    def test_catalogo_verificado(self):
        fabrica = _FabricaFalsa(_tabelas_padrao())
        self.assertEqual(
            carregar_catalogo_verificado(fabrica), {"ITUB", "BBAS"}
        )


class _RespostaFalsa:
    def __init__(self, status_code, content=b"", content_type="image/png"):
        self.status_code = status_code
        self.content = content
        self.headers = {"Content-Type": content_type}


def _get_falso(respostas):
    """GET falso: respostas[(ticker, fallback)] -> _RespostaFalsa.

    ``fallback`` é "404" quando a URL tem fallback=404 e "monograma"
    quando não tem. URLs com token são aceitas sem inspecionar o valor.
    """

    def get(url, **kwargs):
        assert "pk_teste" in url, "o token precisa ir na URL"
        assert "img.logo.dev/ticker/" in url
        parte = url.split("/ticker/", 1)[1]
        ticker = parte.split(".SA", 1)[0]
        fallback = "404" if "fallback=404" in url else "monograma"
        return respostas.get(
            (ticker, fallback),
            _RespostaFalsa(404, b"", "text/plain"),
        )

    return get


class _GerenteDriveFalso:
    """Drive falso: registra salvamentos; nunca sobrescreve de verdade."""

    def __init__(self):
        self.salvos = []

    def salvar_logo_catalogo(self, chave, conteudo, tipo="", mime_type="image/png"):
        self.salvos.append((chave, tipo, mime_type))
        return {"id": f"id-{chave.lower()}", "name": f"{chave}.png"}


class TestExecutarBackfill(unittest.TestCase):
    def _executar(self, tabelas=None, respostas=None, **kwargs):
        fabrica = _FabricaFalsa(tabelas or _tabelas_padrao())
        gerente = _GerenteDriveFalso()
        get = _get_falso(respostas or {})
        baixar = lambda url: baixar_logo(url, get=get)  # noqa: E731
        with mock.patch.object(
            backfill_logos,
            "sincronizar_logos",
            return_value={"adicionados": ["PETR"]},
        ) as sincronizar:
            resumo = executar_backfill(
                gerente, fabrica, baixar=baixar, **kwargs
            )
        return resumo, gerente, fabrica, sincronizar

    def test_fluxo_completo_por_classe(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        respostas = {
            ("PETR4", "404"): _RespostaFalsa(200, png),
            ("VALE3", "404"): _RespostaFalsa(404),
            ("VALE3", "monograma"): _RespostaFalsa(200, png),
            ("MXRF11", "404"): _RespostaFalsa(404),
            ("MXRF11", "monograma"): _RespostaFalsa(404),
            ("BOVA11", "404"): _RespostaFalsa(200, png),
            ("AAPL34", "404"): _RespostaFalsa(200, png),
        }
        resumo, gerente, _, sincronizar = self._executar(respostas=respostas)
        self.assertTrue(resumo["ok"])
        # ITUB já estava verificado no catálogo: pulado, sem download.
        self.assertEqual(resumo["classes"]["acao"]["total"], 3)
        self.assertEqual(resumo["classes"]["acao"]["pulados"], 1)
        self.assertEqual(resumo["classes"]["acao"]["buscados"], 2)
        self.assertEqual(resumo["classes"]["acao"]["reais"], 1)
        self.assertEqual(resumo["classes"]["acao"]["monogramas"], 1)
        self.assertEqual(resumo["classes"]["fii"]["falhados"], 2)
        self.assertEqual(
            resumo["classes"]["fii"]["falhas"],
            [
                {"chave": "KNSC11", "motivo": "Logo.dev HTTP 404"},
                {"chave": "MXRF11", "motivo": "Logo.dev HTTP 404"},
            ],
        )
        self.assertEqual(resumo["totais"]["buscados"], 4)
        self.assertEqual(resumo["totais"]["falhados"], 2)
        self.assertEqual(resumo["totais"]["pulados"], 1)
        # Salvos no Drive com a chave e a subpasta certas.
        self.assertEqual(
            gerente.salvos,
            [
                ("PETR", "acao", "image/png"),
                ("VALE", "acao", "image/png"),
                ("BOVA11", "etf", "image/png"),
                ("AAPL34", "bdr", "image/png"),
            ],
        )
        # A sincronização final registra tudo no catálogo e no cache.
        sincronizar.assert_called_once()
        self.assertEqual(resumo["sincronizacao"], {"adicionados": ["PETR"]})
        # O token nunca aparece no resumo.
        self.assertNotIn("pk_teste", json.dumps(resumo))

    def test_dry_run_nao_baixa_nem_grava(self):
        respostas = {("PETR4", "404"): _RespostaFalsa(200, b"")}
        resumo, gerente, _, sincronizar = self._executar(
            respostas=respostas, dry_run=True
        )
        self.assertTrue(resumo["ok"])
        self.assertTrue(resumo["dry_run"])
        self.assertEqual(gerente.salvos, [])
        sincronizar.assert_not_called()
        self.assertEqual(resumo["classes"]["acao"]["buscados"], 2)

    def test_sem_token_falha_antes_de_tudo(self):
        tabelas = _tabelas_padrao()
        tabelas["cache_logos_telegram"] = []
        with mock.patch.dict("os.environ", {}, clear=True):
            resumo, gerente, _, sincronizar = self._executar(tabelas=tabelas)
        self.assertFalse(resumo["ok"])
        self.assertEqual(gerente.salvos, [])
        sincronizar.assert_not_called()
        self.assertIn("token do Logo.dev indisponível", resumo["erros"][0])

    def test_limite_corta_o_universo(self):
        resumo, _, _, _ = self._executar(limite=2)
        self.assertEqual(resumo["totais"]["total"], 2)
        self.assertEqual(resumo["classes"]["acao"]["total"], 2)
        self.assertEqual(resumo["classes"]["fii"]["total"], 0)
        self.assertEqual(resumo["classes"]["etf"]["total"], 0)
        self.assertEqual(resumo["classes"]["bdr"]["total"], 0)

    def test_falha_ao_salvar_no_drive(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        respostas = {("PETR4", "404"): _RespostaFalsa(200, png)}

        class _GerenteQueFalha(_GerenteDriveFalso):
            def salvar_logo_catalogo(self, chave, conteudo, tipo="", mime_type="image/png"):
                raise RuntimeError("Drive fora do ar")

        fabrica = _FabricaFalsa(_tabelas_padrao())
        gerente = _GerenteQueFalha()
        get = _get_falso(respostas)
        baixar = lambda url: baixar_logo(url, get=get)  # noqa: E731
        with mock.patch.object(
            backfill_logos,
            "sincronizar_logos",
            return_value={},
        ):
            resumo = executar_backfill(
                gerente, fabrica, classes=("acao",), baixar=baixar
            )
        self.assertTrue(resumo["ok"])
        self.assertEqual(resumo["classes"]["acao"]["falhados"], 2)
        self.assertEqual(
            resumo["classes"]["acao"]["falhas"][0]["chave"], "PETR"
        )
        self.assertIn(
            "Drive fora do ar",
            resumo["classes"]["acao"]["falhas"][0]["motivo"],
        )


if __name__ == "__main__":
    unittest.main()

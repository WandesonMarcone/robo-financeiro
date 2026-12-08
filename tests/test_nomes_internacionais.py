import unittest

from services.nomes_internacionais import anexar_nomes_internacionais, resolver_nome


class Resultado:
    def __init__(self, valor):
        self.valor = valor

    def scalar(self):
        return self.valor


class SessaoFalsa:
    """Sessão mínima: só responde SELECT nome e registra upserts."""

    def __init__(self, nomes=None):
        self.nomes = dict(nomes or {})
        self.upserts = []

    def execute(self, stmt, params=None):
        if "SELECT nome" in str(stmt):
            return Resultado(self.nomes.get((params or {}).get("ticker")))
        self.upserts.append(dict(params or {}))
        return Resultado(None)


def _nunca_chamado(*_args, **_kwargs):
    raise AssertionError("não deve consultar a fonte")


class NomesInternacionaisTest(unittest.TestCase):
    def test_nome_em_cache_evita_nova_consulta(self):
        sessao = SessaoFalsa({"AAPL34": "Apple Inc."})
        nome = resolver_nome(sessao, "AAPL34", "BDR", token="t",
                             consultar_brapi=_nunca_chamado,
                             consultar_yahoo=_nunca_chamado)
        self.assertEqual(nome, "Apple Inc.")
        self.assertEqual(sessao.upserts, [])

    def test_nome_igual_ao_ticker_nao_vale_como_cache(self):
        """O cadastro automático grava o nome da lista Brapi, que muitas
        vezes é só o ticker (ex.: NVDC34). Isso não é nome de empresa."""
        sessao = SessaoFalsa({"NVDC34": "NVDC34"})
        nome = resolver_nome(sessao, "NVDC34", "BDR", token="t",
                             consultar_brapi=lambda t, tk: "NVIDIA Corporation",
                             consultar_yahoo=_nunca_chamado)
        self.assertEqual(nome, "NVIDIA Corporation")
        self.assertEqual(sessao.upserts[0]["nome"], "NVIDIA Corporation")
        self.assertEqual(sessao.upserts[0]["ticker"], "NVDC34")

    def test_brapi_falha_cai_para_yahoo(self):
        sessao = SessaoFalsa()

        def brapi_falha(_ticker, _token):
            raise RuntimeError("brapi fora do ar")

        nome = resolver_nome(sessao, "AAPL34", "BDR", token="t",
                             consultar_brapi=brapi_falha,
                             consultar_yahoo=lambda t: "Apple Inc.")
        self.assertEqual(nome, "Apple Inc.")
        self.assertEqual(sessao.upserts[0]["nome"], "Apple Inc.")

    def test_sem_nome_em_lugar_nenhum_usa_ticker(self):
        sessao = SessaoFalsa()
        nome = resolver_nome(sessao, "NVDC34", "BDR", token="t",
                             consultar_brapi=lambda t, tk: None,
                             consultar_yahoo=lambda t: "NVDC34")
        self.assertIsNone(nome)
        self.assertEqual(sessao.upserts, [])

    def test_acao_nao_resolve_nome(self):
        sessao = SessaoFalsa({"PETR4": "Petroleo Brasileiro SA"})
        self.assertIsNone(resolver_nome(sessao, "PETR4", "ACAO", token="t",
                                        consultar_brapi=_nunca_chamado,
                                        consultar_yahoo=_nunca_chamado))

    def test_anexar_preenche_so_etf_bdr(self):
        sessao = SessaoFalsa({"IVVB11": "ISHARES S&P 500"})
        eventos = [{"ticker": "ACAO3", "classe": "ACAO", "variacao": -5.0},
                   {"ticker": "IVVB11", "classe": "ETF", "variacao": -6.0},
                   {"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0}]
        anexar_nomes_internacionais(
            sessao, eventos, token="t",
            consultar_brapi=lambda t, tk: "Apple Inc." if t == "AAPL34" else None,
            consultar_yahoo=_nunca_chamado)
        self.assertNotIn("nome", eventos[0])
        self.assertEqual(eventos[1]["nome"], "ISHARES S&P 500")
        self.assertEqual(eventos[2]["nome"], "Apple Inc.")


if __name__ == "__main__":
    unittest.main()

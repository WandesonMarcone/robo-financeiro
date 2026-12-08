import inspect
import unittest

from services.nomes_internacionais import anexar_nomes_cadastrados, nome_cadastrado


class Resultado:
    def __init__(self, valor):
        self.valor = valor

    def scalar(self):
        return self.valor


class SessaoSomenteLeitura:
    """Sessão mínima: responde SELECT nome e registra todo SQL executado."""

    def __init__(self, nomes=None):
        self.nomes = dict(nomes or {})
        self.comandos = []

    def execute(self, stmt, params=None):
        self.comandos.append(str(stmt))
        if "SELECT nome" in str(stmt):
            return Resultado(self.nomes.get((params or {}).get("ticker")))
        return Resultado(None)


class NomesCadastradosTest(unittest.TestCase):
    def test_nome_guardado_e_devolvido(self):
        sessao = SessaoSomenteLeitura({"AAPL34": "Apple Inc."})
        self.assertEqual(nome_cadastrado(sessao, "AAPL34"), "Apple Inc.")

    def test_nome_igual_ao_ticker_nao_vale_como_nome(self):
        """O cadastro automático grava o nome da lista Brapi, que muitas
        vezes é só o ticker (ex.: NVDC34). Isso não é nome de empresa."""
        sessao = SessaoSomenteLeitura({"NVDC34": "NVDC34"})
        self.assertIsNone(nome_cadastrado(sessao, "NVDC34"))

    def test_nome_ausente_devolve_none(self):
        sessao = SessaoSomenteLeitura()
        self.assertIsNone(nome_cadastrado(sessao, "NVDC34"))

    def test_anexar_preenche_so_etf_bdr_com_nome_guardado(self):
        sessao = SessaoSomenteLeitura({"IVVB11": "ISHARES S&P 500"})
        eventos = [{"ticker": "ACAO3", "classe": "ACAO", "variacao": -5.0},
                   {"ticker": "IVVB11", "classe": "ETF", "variacao": -6.0},
                   {"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0}]
        anexar_nomes_cadastrados(sessao, eventos)
        self.assertNotIn("nome", eventos[0])
        self.assertEqual(eventos[1]["nome"], "ISHARES S&P 500")
        # Sem nome guardado, o evento segue só com o ticker.
        self.assertNotIn("nome", eventos[2])

    def test_anexar_e_somente_leitura(self):
        """O Radar nunca busca nome e nunca escreve no Neon: só SELECTs,
        nenhum INSERT/UPDATE, e a função nem aceita token de fonte."""
        sessao = SessaoSomenteLeitura({"AAPL34": "Apple Inc."})
        eventos = [{"ticker": "AAPL34", "classe": "BDR", "variacao": 5.0}]
        anexar_nomes_cadastrados(sessao, eventos)
        self.assertEqual(eventos[0]["nome"], "Apple Inc.")
        self.assertTrue(sessao.comandos)
        for comando in sessao.comandos:
            texto = comando.upper()
            self.assertIn("SELECT", texto)
            self.assertNotIn("INSERT", texto)
            self.assertNotIn("UPDATE", texto)
        self.assertNotIn("token", inspect.signature(anexar_nomes_cadastrados).parameters)


if __name__ == "__main__":
    unittest.main()

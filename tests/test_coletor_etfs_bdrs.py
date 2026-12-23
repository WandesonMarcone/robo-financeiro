import sys
import types
import unittest
from unittest import mock

import pandas as pd

# coletar_instrumento importa SessionDB de atualizador_documentos mesmo
# quando recebe session_factory; o stub evita carregar gspread/telebot
# no teste (o teste não precisa deles).
_modulo_docs = types.ModuleType("atualizador_documentos")
_modulo_docs.SessionDB = object


from services.coletor_etfs_bdrs import _faltam_dados_cadastro, coletar_instrumento


def _historico():
    datas = pd.date_range("2026-11-01", periods=30, freq="B")
    return pd.DataFrame({
        "Open": [100.0] * 30, "High": [101.0] * 30, "Low": [99.0] * 30,
        "Close": [100.0 + i * 0.1 for i in range(30)],
        "Volume": [1000] * 30,
    }, index=datas)


INFO_NVIDIA = {
    "longName": "NVIDIA Corporation", "sector": "Technology",
    "industry": "Semiconductors", "country": "United States",
    "marketCap": 3_000_000_000_000, "totalAssets": None,
    "dividendYield": 0.01, "trailingPE": 10, "priceToBook": 1.2,
    "returnOnEquity": 0.1, "profitMargins": 0.2, "totalDebt": 1000,
    "totalCash": 500, "enterpriseToEbitda": 8, "currency": "BRL",
}


class Resultado:
    def __init__(self, linhas=None):
        self.linhas = linhas

    def mappings(self):
        return self

    def first(self):
        return self.linhas[0] if self.linhas else None

    def all(self):
        return self.linhas or []


class SessaoColeta:
    """Sessão mínima: devolve a linha do instrumento e registra UPDATEs."""

    def __init__(self, instrumento):
        self.instrumento = dict(instrumento)
        self.updates = []
        self.comandos = []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.comandos.append(sql)
        if sql.strip().upper().startswith("SELECT"):
            return Resultado([self.instrumento])
        if "UPDATE instrumentos_internacionais" in sql:
            self.updates.append(dict(params or {}))
        return Resultado()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class PapelFalso:
    instancias = 0

    def __init__(self, simbolo, info=None):
        PapelFalso.instancias += 1
        self.simbolo = simbolo
        self._info = dict(info or INFO_NVIDIA)

    def history(self, period, interval, auto_adjust):
        return _historico()

    def get_info(self):
        return dict(self._info)


def _modulo_yahoo(info=None):
    modulo = types.ModuleType("yfinance")
    modulo.Ticker = lambda simbolo: PapelFalso(simbolo, info)
    return modulo


def _instrumento(**extras):
    base = {"id": 7, "ticker": "NVDC34", "tipo": "BDR", "nome": "NVDC34",
            "simbolo_yahoo_br": "NVDC34.SA", "setor": None, "subsetor": None,
            "pais": None, "valor_mercado": None, "sec_cik": None}
    base.update(extras)
    return base


class ColetarEnriquecimentoTest(unittest.TestCase):
    def test_coleta_preenche_descritivos_faltantes_com_o_info_ja_buscado(self):
        """A coleta noturna completa os descritivos com o Yahoo que ela
        já buscou para o preço: nenhuma chamada extra de rede."""
        sessao = SessaoColeta(_instrumento())
        PapelFalso.instancias = 0
        with (mock.patch.dict(sys.modules, {"atualizador_documentos": _modulo_docs, "yfinance": _modulo_yahoo()}),
              mock.patch("urllib.request.urlopen",
                         side_effect=AssertionError("rede extra na coleta")),
              mock.patch("requests.get",
                         side_effect=AssertionError("rede extra na coleta"))):
            resultado = coletar_instrumento(
                "NVDC34", session_factory=lambda: sessao, espelhar_planilha=False)
        self.assertIsNotNone(resultado["preco"])
        # Uma única instância do Ticker: history + info no mesmo objeto.
        self.assertEqual(PapelFalso.instancias, 1)
        self.assertEqual(len(sessao.updates), 1)
        update = sessao.updates[0]
        self.assertEqual(update["nome"], "NVIDIA Corporation")
        self.assertEqual(update["setor"], "Technology")
        self.assertEqual(update["subsetor"], "Semiconductors")
        self.assertEqual(update["pais"], "United States")
        self.assertEqual(update["valor_mercado"], 3_000_000_000_000.0)

    def test_falha_de_enriquecimento_nao_quebra_a_coleta(self):
        sessao = SessaoColeta(_instrumento())
        with (mock.patch.dict(sys.modules, {"atualizador_documentos": _modulo_docs, "yfinance": _modulo_yahoo()}),
              mock.patch("services.nomes_internacionais.enriquecer_dados",
                         side_effect=RuntimeError("yahoo fora do ar"))):
            resultado = coletar_instrumento(
                "NVDC34", session_factory=lambda: sessao, espelhar_planilha=False)
        self.assertIsNotNone(resultado["preco"])
        # O nome do info direto continua valendo; os demais ficam para
        # a próxima visita.
        self.assertEqual(sessao.updates[0]["nome"], "NVIDIA Corporation")
        self.assertIsNone(sessao.updates[0]["setor"])

    def test_segunda_passagem_nao_altera_descritivos_ja_gravados(self):
        """Escrever uma vez: com os descritivos já gravados, a visita
        seguinte nem chama o enriquecimento e o UPDATE só preenche o
        que está nulo."""
        sessao = SessaoColeta(_instrumento(
            nome="NVIDIA Corporation", setor="Technology",
            subsetor="Semiconductors", pais="United States",
            valor_mercado=3_000_000_000_000.0))
        info_outro = dict(INFO_NVIDIA, longName="Nvidia Corp",
                          sector="Other", industry="Other",
                          country="Brazil", marketCap=1.0)
        with (mock.patch.dict(sys.modules, {"atualizador_documentos": _modulo_docs, "yfinance": _modulo_yahoo(info_outro)}),
              mock.patch("services.nomes_internacionais.enriquecer_dados",
                         side_effect=AssertionError("não deve enriquecer dado completo"))):
            resultado = coletar_instrumento(
                "NVDC34", session_factory=lambda: sessao, espelhar_planilha=False)
        self.assertIsNotNone(resultado["preco"])
        update = sessao.updates[0]
        # Nada a preencher: os params vão nulos e o SQL protege o guardado.
        self.assertIsNone(update["setor"])
        self.assertIsNone(update["subsetor"])
        self.assertIsNone(update["pais"])
        self.assertIsNone(update["valor_mercado"])
        sql = next(c for c in sessao.comandos
                   if "UPDATE instrumentos_internacionais" in c)
        self.assertIn("CASE WHEN nome IS NULL OR UPPER(TRIM(nome))=:ticker", sql)
        self.assertIn("COALESCE(setor,:setor)", sql)
        self.assertIn("COALESCE(subsetor,:subsetor)", sql)
        self.assertIn("COALESCE(pais,:pais)", sql)
        self.assertIn("COALESCE(valor_mercado,:valor_mercado)", sql)

    def test_faltam_dados_cadastro(self):
        self.assertTrue(_faltam_dados_cadastro(_instrumento(), "NVDC34"))
        self.assertTrue(_faltam_dados_cadastro(
            _instrumento(nome="NVIDIA Corporation"), "NVDC34"))
        self.assertFalse(_faltam_dados_cadastro(_instrumento(
            nome="NVIDIA Corporation", setor="Technology",
            subsetor="Semiconductors", pais="United States",
            valor_mercado=3_000_000_000_000.0), "NVDC34"))
        self.assertFalse(_faltam_dados_cadastro(
            _instrumento(tipo="CRIPTO", nome="Bitcoin"), "BTCBRL"))


if __name__ == "__main__":
    unittest.main()

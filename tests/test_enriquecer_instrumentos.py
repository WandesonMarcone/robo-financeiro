import os
import unittest
from unittest import mock

from scripts.enriquecer_instrumentos_internacionais import executar as executar_backfill
from services.coletor_etfs_bdrs import registrar_instrumento
from services.descoberta_instrumentos import candidatos_b3, descobrir_e_cadastrar
from services.nomes_internacionais import enriquecer_dados


class Resposta:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class PlanilhaIndisponivel:
    def worksheet(self, _nome):
        raise RuntimeError("Sheets indisponível")


class ResultadoSQL:
    def __init__(self, linha=None):
        self.linha = linha or {"id": 1, "ticker": "NOVO11", "tipo": "ETF"}

    def mappings(self):
        return self

    def one(self):
        return self.linha


class SessaoRegistro:
    """Sessão mínima: captura o SQL e os parâmetros do INSERT/UPDATE."""

    def __init__(self):
        self.comandos = []

    def execute(self, stmt, params=None):
        self.comandos.append((str(stmt), dict(params or {})))
        return ResultadoSQL()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class SessaoBackfill:
    """Sessão mínima para o backfill: SELECT devolve linhas, UPDATE é registrado."""

    def __init__(self, linhas):
        self.linhas = linhas
        self.updates = []
        self.select_params = None

    def execute(self, stmt, params=None):
        sql = str(stmt)
        if sql.strip().upper().startswith("SELECT"):
            self.select_params = dict(params or {})
            return ResultadoLista(self.linhas)
        self.updates.append(dict(params or {}))
        return ResultadoLista([])

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class ResultadoLista:
    def __init__(self, linhas):
        self.linhas = linhas

    def mappings(self):
        return self

    def all(self):
        return self.linhas


class EnriquecerInstrumentosTests(unittest.TestCase):
    def test_lista_brapi_mapeia_setor_subsetor_e_valor_mercado(self):
        payload = {"requestedAt": "2026-11-24T10:00:00Z", "stocks": [
            {"stock": "NVDC34", "name": "NVDC34", "close": 15.46,
             "change": -6.02, "volume": 29607898, "subType": "bdr",
             "sector": "Electronic Technology", "subsector": "Semiconductors",
             "market_cap": 17991824770815.746},
        ]}
        itens = candidatos_b3("BDR", get=lambda *_a, **_k: Resposta(payload))
        self.assertEqual(itens[0]["setor"], "Electronic Technology")
        self.assertEqual(itens[0]["subsetor"], "Semiconductors")
        self.assertEqual(itens[0]["valor_mercado"], 17991824770815.746)

    def test_enriquecer_usa_brapi_para_nome_e_yahoo_para_o_resto(self):
        dados = enriquecer_dados(
            "AAPL34", "BDR", token="tok",
            consultar_brapi=lambda t, tk: "Apple Inc.",
            consultar_info_yahoo=lambda t: {
                "longName": "Apple Inc.", "sector": "Technology",
                "industry": "Consumer Electronics", "country": "United States",
                "marketCap": 3_000_000_000_000},
        )
        self.assertEqual(dados, {
            "nome": "Apple Inc.", "setor": "Technology",
            "subsetor": "Consumer Electronics", "pais": "United States",
            "valor_mercado": 3_000_000_000_000.0,
        })

    def test_enriquecer_brapi_falha_cai_para_yahoo(self):
        def brapi_falha(_ticker, _token):
            raise RuntimeError("brapi fora do ar")

        dados = enriquecer_dados(
            "AAPL34", "BDR", token="tok", consultar_brapi=brapi_falha,
            consultar_info_yahoo=lambda t: {"longName": "Apple Inc."},
        )
        self.assertEqual(dados, {"nome": "Apple Inc."})

    def test_enriquecer_descarta_nome_igual_ao_ticker_e_classe_invalida(self):
        dados = enriquecer_dados(
            "NVDC34", "BDR", token="tok",
            consultar_brapi=lambda t, tk: "NVDC34",
            consultar_info_yahoo=lambda t: {"longName": "NVDC34"},
        )
        self.assertEqual(dados, {})
        self.assertEqual(enriquecer_dados("PETR4", "ACAO", token="tok"), {})

    def test_descoberta_resolve_nome_igual_ao_ticker_antes_de_cadastrar(self):
        payload = {"stocks": [
            {"stock": "NVDC34", "name": "NVDC34", "close": 15.46,
             "change": -6.02, "volume": 2_000_000, "subType": "bdr",
             "sector": "Electronic Technology", "subsector": "Semiconductors",
             "market_cap": 17991824770815.746},
        ]}
        chamados = []
        vistos = {}

        def enriquecer_falso(ticker, tipo, token=None):
            vistos["token"] = token
            return {"nome": "NVIDIA Corporation", "pais": "United States"}

        with mock.patch.dict(os.environ, {"BRAPI_TOKEN": "tok-teste"}):
            resultado = descobrir_e_cadastrar(
                "BDR", planilha=PlanilhaIndisponivel(),
                buscar_existentes_neon=lambda _tipo: set(),
                get=lambda *_a, **_k: Resposta(payload),
                registrar=lambda *a, **k: chamados.append((a, k)) or {"ticker": a[0]},
                enriquecer=enriquecer_falso,
            )
        self.assertEqual("tok-teste", vistos["token"])
        self.assertEqual(1, len(resultado["adicionados"]))
        kwargs = chamados[0][1]
        self.assertEqual(kwargs["nome"], "NVIDIA Corporation")
        self.assertEqual(kwargs["setor"], "Electronic Technology")
        self.assertEqual(kwargs["subsetor"], "Semiconductors")
        self.assertEqual(kwargs["pais"], "United States")
        self.assertEqual(kwargs["valor_mercado"], 17991824770815.746)

    def test_descoberta_pula_enriquecimento_quando_lista_ja_traz_tudo(self):
        payload = {"stocks": [
            {"stock": "BOVA11", "name": "ISHARES IBOVESPA", "close": 100,
             "change": 1, "volume": 2_000_000, "subType": "etf",
             "sector": "Finance", "subsector": "Index Funds",
             "market_cap": 5_000_000_000},
        ]}

        def enriquecer_nunca(*_args, **_kwargs):
            raise AssertionError("não deve enriquecer dado completo")

        chamados = []
        resultado = descobrir_e_cadastrar(
            "ETF", planilha=PlanilhaIndisponivel(),
            buscar_existentes_neon=lambda _tipo: set(),
            get=lambda *_a, **_k: Resposta(payload),
            registrar=lambda *a, **k: chamados.append((a, k)) or {"ticker": a[0]},
            enriquecer=enriquecer_nunca,
        )
        self.assertEqual(1, len(resultado["adicionados"]))
        self.assertEqual(chamados[0][1]["nome"], "ISHARES IBOVESPA")
        self.assertEqual(chamados[0][1]["setor"], "Finance")

    def test_registro_persiste_novos_campos_com_coalesce(self):
        sessao = SessaoRegistro()
        registrar_instrumento(
            "NVDC34", "BDR", nome="NVIDIA Corporation",
            setor="Electronic Technology", subsetor="Semiconductors",
            pais="United States", valor_mercado=17991824770815.746,
            planilha=PlanilhaIndisponivel(), session_factory=lambda: sessao,
        )
        sql, params = sessao.comandos[0]
        for coluna in ("setor", "subsetor", "pais", "valor_mercado"):
            self.assertIn(coluna, sql)
            self.assertIn(f"COALESCE(EXCLUDED.{coluna}", sql)
        self.assertEqual(params["setor"], "Electronic Technology")
        self.assertEqual(params["pais"], "United States")
        self.assertEqual(params["valor_mercado"], 17991824770815.746)

    def test_backfill_dry_run_nao_grava_nada(self):
        linhas = [{"ticker": "NVDC34", "tipo": "BDR", "nome": "NVDC34",
                   "setor": None, "subsetor": None, "pais": None,
                   "valor_mercado": None}]
        sessao = SessaoBackfill(linhas)
        resumo = executar_backfill(
            limite=20, dry_run=True, session_factory=lambda: sessao,
            enriquecer=lambda t, tipo, token=None: {
                "nome": "NVIDIA Corporation", "setor": "Electronic Technology"},
        )
        self.assertEqual(sessao.updates, [])
        self.assertEqual(resumo["gravados"], 0)
        self.assertEqual(resumo["itens"][0]["status"], "PLANEJADO")
        self.assertEqual(resumo["itens"][0]["preenchidos"],
                         {"nome": "NVIDIA Corporation", "setor": "Electronic Technology"})

    def test_backfill_so_preenche_campos_vazios(self):
        linhas = [{"ticker": "NVDC34", "tipo": "BDR", "nome": "NVDC34",
                   "setor": None, "subsetor": None, "pais": "United States",
                   "valor_mercado": None}]
        sessao = SessaoBackfill(linhas)
        resumo = executar_backfill(
            limite=20, session_factory=lambda: sessao,
            enriquecer=lambda t, tipo, token=None: {
                "nome": "NVIDIA Corporation", "setor": "Electronic Technology",
                "pais": "Brazil", "valor_mercado": 17991824770815.746},
        )
        self.assertEqual(resumo["gravados"], 1)
        self.assertEqual(1, len(sessao.updates))
        update = sessao.updates[0]
        self.assertEqual(update["nome"], "NVIDIA Corporation")
        self.assertEqual(update["setor"], "Electronic Technology")
        self.assertEqual(update["valor_mercado"], 17991824770815.746)
        self.assertNotIn("pais", update)

    def test_backfill_respeita_limite_e_filtro_de_ticker(self):
        sessao = SessaoBackfill([])
        executar_backfill(ticker="NVDC34", limite=5, dry_run=True,
                          session_factory=lambda: sessao,
                          enriquecer=lambda *a, **k: {})
        self.assertEqual(sessao.select_params["limite"], 5)
        self.assertEqual(sessao.select_params["ticker"], "NVDC34")


if __name__ == "__main__":
    unittest.main()

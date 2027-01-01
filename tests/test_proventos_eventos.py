import json
import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch

import pandas as pd
import requests

from services.proventos_eventos import (
    coletar_proventos_eventos, conciliar_pagamentos_b3, extrair_eventos_yahoo,
    extrair_proventos_oficiais_b3,
    selecionar_lote, listar_universo_planilha, IdentidadeB3NaoResolvida,
)


class WorksheetNotFound(Exception):
    pass


class Aba:
    def __init__(self, linhas, eventos):
        self.linhas = linhas
        self.eventos = eventos
        self.row_count = 1000

    def add_rows(self, quantidade):
        self.row_count += quantidade

    def get_all_values(self):
        return self.linhas

    def update(self, valores, intervalo, value_input_option=None):
        self.eventos.append(("cabecalho", intervalo))
        self.linhas = valores

    def batch_update(self, atualizacoes, value_input_option=None):
        self.eventos.append(("planilha", atualizacoes))

    def freeze(self, **_kwargs):
        return None


class Planilha:
    def __init__(self, eventos):
        self.eventos = eventos
        self.abas = {
            "BD_Acoes": Aba([["TICKER"], ["BBAS3"]], eventos),
            "BD_FIIs": Aba([["TICKER"]], eventos),
            "BD_ETFs": Aba([["TICKER"]], eventos),
            "BD_BDRs": Aba([["TICKER"]], eventos),
        }

    def worksheet(self, nome):
        if nome not in self.abas:
            raise WorksheetNotFound(nome)
        return self.abas[nome]

    def add_worksheet(self, title, rows, cols):
        aba = Aba([], self.eventos)
        self.abas[title] = aba
        return aba


class Papel:
    def history(self, **_kwargs):
        indice = pd.to_datetime(["2026-11-10", "2026-11-11"])
        return pd.DataFrame({
            "Dividends": [0.50, 0], "Capital Gains": [0, 0],
            "Stock Splits": [0, 2.0], "Close": [20, 10],
        }, index=indice)


class Sessao:
    def __init__(self, eventos):
        self.eventos = eventos

    def execute(self, _sql, parametros):
        self.eventos.append(("neon", parametros["identificador"]))
        retorno = Mock()
        retorno.mappings.return_value.one.return_value = {
            chave: parametros[chave]
            for chave in ("data_pagamento", "fonte", "qualidade_fonte")
            if chave in parametros
        }
        return retorno

    def commit(self):
        self.eventos.append(("commit",))

    def rollback(self):
        self.eventos.append(("rollback",))

    def close(self):
        return None


class ProventosEventosTests(unittest.TestCase):
    def test_b3_retem_pagamento_oficial_da_mesma_classe(self):
        class Resposta:
            def __init__(self, dados):
                self.dados = dados

            def raise_for_status(self):
                return None

            def json(self):
                return self.dados

        def get(url, **_kwargs):
            if "GetInitialCompanies" in url:
                return Resposta({"results": [{"issuingCompany": "PETR", "codeCVM": "9512"}]})
            if "GetDetail" in url:
                return Resposta(json.dumps({"otherCodes": [
                    {"code": "PETR3", "isin": "BRPETRACNOR9"},
                    {"code": "PETR4", "isin": "BRPETRACNPR6"},
                ]}))
            self.assertIn("GetListedSupplementCompany", url)
            return Resposta([{"code": "PETR", "cashDividends": [
                {"assetIssued": "BRPETRACNPR6", "isinCode": "BRPETRACNPR6", "paymentDate": "21/12/2026", "lastDatePrior": "21/08/2026", "rate": "0,47156696", "label": "DIVIDENDO"},
                {"assetIssued": "BRPETRACNOR9", "isinCode": "BRPETRACNOR9", "paymentDate": "23/11/2026", "lastDatePrior": "21/08/2026", "rate": "0,47156696"},
            ]}])

        itens = extrair_proventos_oficiais_b3("PETR4", http_get=get)
        self.assertEqual(1, len(itens))
        self.assertEqual("BRPETRACNPR6", itens[0]["isin"])
        self.assertEqual(date(2026, 12, 21), itens[0]["data_pagamento"])
        self.assertEqual(date(2026, 8, 21), itens[0]["data_com"])

    def test_b3_preserva_classe_bdr(self):
        class Resposta:
            def __init__(self, dados):
                self.dados = dados

            def raise_for_status(self):
                return None

            def json(self):
                return self.dados

        def get(url, **_kwargs):
            if "GetInitialCompanies" in url:
                return Resposta({"results": [{"issuingCompany": "AAPL", "codeCVM": "123"}]})
            if "GetDetail" in url:
                return Resposta({"otherCodes": [{"code": "AAPL34", "isin": "BRAAPLBDR001"}]})
            return Resposta([{"code": "AAPL", "cashDividends": [{
                "isinCode": "BRAAPLBDR001", "paymentDate": "21/12/2026",
                "lastDatePrior": "20/12/2026", "rate": "0,10",
            }]}])

        itens = extrair_proventos_oficiais_b3("AAPL34", http_get=get, classe="BDR")
        self.assertEqual("BDR", itens[0]["classe"])

    def test_data_oficial_divergente_fica_em_conflito(self):
        sessao = Mock()
        sessao.execute.return_value.mappings.return_value.all.return_value = [{
            "id": 10, "identificador": "evento", "data_pagamento": date(2026, 11, 23),
        }]
        resultado = conciliar_pagamentos_b3(sessao, "PETR4", oficiais=[{
            "ticker": "PETR4", "classe": "ACAO", "isin": "BRPETRACNPR6",
            "data_com": date(2026, 8, 21), "data_pagamento": date(2026, 12, 21),
            "valor_unitario": 0.47, "tipo_original": "DIVIDENDO",
            "fonte": "B3_LISTED_COMPANIES", "url_fonte": "https://www.b3.com.br/",
        }])

        self.assertEqual(1, resultado["conflitos"])
        self.assertEqual(0, resultado["confirmados"])
        self.assertEqual(2, sessao.execute.call_count)
        self.assertEqual("CONFLITO", sessao.execute.call_args.args[1]["status"])

    def test_lote_rotativo_nao_repete_sempre_o_inicio(self):
        tickers = ["A", "B", "C", "D", "E"]
        primeiro = selecionar_lote(tickers, 2, hoje=date(2026, 11, 24))
        segundo = selecionar_lote(tickers, 2, hoje=date(2026, 11, 25))
        self.assertNotEqual(primeiro, segundo)

    def test_prioritario_fora_da_fatia_entra_primeiro(self):
        tickers = ["A", "B", "C", "D", "E"]
        rotacao = selecionar_lote(tickers, 2, hoje=date(2026, 11, 24))
        fora = next(t for t in tickers if t not in rotacao)
        lote = selecionar_lote(tickers, 2, hoje=date(2026, 11, 24),
                               prioritarios=[fora])
        self.assertIn(fora, lote)
        self.assertEqual(2, len(lote))

    def test_prioritario_nao_duplica_e_respeita_limite(self):
        tickers = ["A", "B", "C", "D", "E"]
        lote = selecionar_lote(tickers, 3, hoje=date(2026, 11, 24),
                               prioritarios=["E", "E", "D", "C", "B"])
        self.assertEqual(3, len(lote))
        self.assertGreaterEqual(len(set(lote) & {"B", "C", "D", "E"}), 2)
        self.assertEqual(len(lote), len(set(lote)))

    def test_sem_prioritarios_mantem_rotacao_atual(self):
        tickers = ["A", "B", "C", "D", "E"]
        self.assertEqual(
            selecionar_lote(tickers, 2, hoje=date(2026, 11, 24)),
            selecionar_lote(tickers, 2, hoje=date(2026, 11, 24), prioritarios=[]),
        )

    def test_coleta_prioriza_sem_provento_e_falha_leitura_nao_bloqueia(self):
        eventos = []
        planilha = Planilha(eventos)
        planilha.abas["BD_Acoes"] = Aba(
            [["TICKER"], ["AAAA3"], ["BBAS3"], ["CCCC3"]], eventos)

        class SessaoCobertos(Sessao):
            def execute(self, sql, parametros=None):
                if parametros is None:
                    retorno = Mock()
                    retorno.mappings.return_value.all.return_value = [
                        {"classe": "ACAO", "ticker": "AAAA3"},
                        {"classe": "ACAO", "ticker": "BBAS3"},
                    ]
                    return retorno
                return super().execute(sql, parametros)

        simbolos = []
        resultado = coletar_proventos_eventos(
            limite_por_classe=1, janela_dias=30, pausa_segundos=0,
            planilha=planilha, session_factory=lambda: SessaoCobertos(eventos),
            ticker_factory=lambda simbolo: simbolos.append(simbolo) or Papel(),
            hoje=date(2026, 11, 24), b3_fetcher=lambda _ticker: [],
        )
        self.assertEqual(["CCCC3.SA"], simbolos)
        self.assertEqual(1, resultado["prioritarios_no_lote"])

        class SessaoQuebrada(Sessao):
            def execute(self, sql, parametros=None):
                if parametros is None:
                    raise RuntimeError("Neon indisponível")
                return super().execute(sql, parametros)

        simbolos.clear()
        resultado = coletar_proventos_eventos(
            limite_por_classe=1, janela_dias=30, pausa_segundos=0,
            planilha=planilha, session_factory=lambda: SessaoQuebrada(eventos),
            ticker_factory=lambda simbolo: simbolos.append(simbolo) or Papel(),
            hoje=date(2026, 11, 24), b3_fetcher=lambda _ticker: [],
        )
        self.assertEqual(1, len(simbolos))
        self.assertEqual(0, resultado["prioritarios_no_lote"])
        self.assertEqual(1, resultado["proventos"])

    def test_reconsulta_falha_transitoria_do_yahoo(self):
        class PapelInstavel:
            chamadas = 0

            def history(self, **_kwargs):
                self.chamadas += 1
                if self.chamadas == 1:
                    raise RuntimeError("falha transitória")
                return Papel().history()

        with patch("services.proventos_eventos.time.sleep") as espera:
            proventos, eventos = extrair_eventos_yahoo(
                "BBAS3", "ACAO", PapelInstavel(), date(2026, 10, 1), date(2026, 11, 1)
            )
        self.assertEqual(1, len(proventos))
        self.assertEqual(1, len(eventos))
        espera.assert_called_once_with(3.0)

    def test_neon_e_confirmado_antes_do_espelho_planilha(self):
        eventos = []
        resultado = coletar_proventos_eventos(
            limite_por_classe=1, janela_dias=30, pausa_segundos=0,
            planilha=Planilha(eventos), session_factory=lambda: Sessao(eventos),
            ticker_factory=lambda _simbolo: Papel(), hoje=date(2026, 11, 24),
            b3_fetcher=lambda _ticker: [],
        )
        tipos = [item[0] for item in eventos]
        self.assertEqual(1, resultado["proventos"])
        self.assertEqual(1, resultado["eventos"])
        self.assertLess(tipos.index("neon"), tipos.index("planilha"))
        self.assertEqual("NEON_ANTES_PLANILHA", resultado["ordem_persistencia"])


    def test_indisponibilidade_b3_preserva_lote_complementar(self):
        operacoes = []

        def b3_indisponivel(_ticker):
            raise requests.ConnectionError("B3 indisponível")

        resultado = coletar_proventos_eventos(
            limite_por_classe=1, janela_dias=30, pausa_segundos=0,
            planilha=Planilha(operacoes), session_factory=lambda: Sessao(operacoes),
            ticker_factory=lambda _simbolo: Papel(), hoje=date(2026, 11, 24),
            b3_fetcher=b3_indisponivel,
        )

        self.assertEqual(1, resultado["processados"])
        self.assertEqual(1, resultado["proventos"])
        self.assertEqual(1, resultado["eventos"])
        self.assertEqual("CONSULTA_B3_PENDENTE", resultado["falhas"][0]["erro"])
        self.assertIn(("commit",), operacoes)
        self.assertNotIn(("rollback",), operacoes)

    def test_b3_fora_do_ar_para_de_tentar_apos_tres_falhas(self):
        eventos = []
        planilha = Planilha(eventos)
        planilha.abas["BD_Acoes"] = Aba(
            [["TICKER"]] + [[f"AAA{i}3"] for i in range(5)], eventos)
        chamadas = []

        def b3_timeout(ticker):
            chamadas.append(ticker)
            raise requests.ReadTimeout("B3 lenta")

        resultado = coletar_proventos_eventos(
            limite_por_classe=5, janela_dias=30, pausa_segundos=0,
            planilha=planilha, session_factory=lambda: Sessao(eventos),
            ticker_factory=lambda _simbolo: Papel(), hoje=date(2026, 11, 24),
            b3_fetcher=b3_timeout,
        )
        self.assertEqual(3, len(chamadas))
        self.assertEqual(2, resultado["b3_pulada_apos_falhas"])
        self.assertEqual(5, resultado["processados"])
        self.assertEqual(3, len(resultado["falhas"]))

    def test_oficial_fora_da_janela_nao_e_pendencia_da_rodada(self):
        sessao = Mock()
        sessao.execute.return_value.mappings.return_value.all.return_value = []
        resultado = conciliar_pagamentos_b3(sessao, "PETR4", oficiais=[{
            "ticker": "PETR4", "classe": "ACAO", "isin": "BRPETRACNPR6",
            "data_com": date(2025, 1, 10), "data_pagamento": date(2025, 2, 10),
            "valor_unitario": 0.47, "tipo_original": "DIVIDENDO",
            "fonte": "B3_LISTED_COMPANIES", "url_fonte": "https://www.b3.com.br/",
        }], desde=date(2026, 10, 1))
        self.assertEqual(0, resultado["pendentes"])
        self.assertEqual(1, resultado["pendentes_fora_janela"])


    def test_prioridades_nao_impedem_cobertura_da_base(self):
        tickers = [f"T{i:02}" for i in range(37)]
        prioridade = tickers[:25]
        inicial = date(2026, 11, 24)
        for limite in (1, 5, 20):
            cobertos = set()
            for dia in range(2 * len(tickers)):
                lote = selecionar_lote(tickers, limite, hoje=inicial + timedelta(days=dia),
                                       prioritarios=prioridade)
                self.assertEqual(limite, len(set(lote)))
                cobertos.update(lote)
            self.assertEqual(set(tickers), cobertos)

    def test_universo_fii_usa_sucessores_sem_duplicar(self):
        planilha = Planilha([])
        planilha.abas["BD_FIIs"] = Aba([["TICKER"], ["CVBI11"], ["PCIP11"],
                                      ["HSRE11"], ["BTRU11"]], [])
        universo = listar_universo_planilha(planilha, referencia=date(2026, 12, 31))
        self.assertEqual(["BTRU11", "PCIP11"], universo["FII"])
        self.assertEqual(["CVBI11", "HSRE11"], listar_universo_planilha(
            planilha, referencia=date(2025, 7, 1))["FII"])

    def test_yahoo_vazio_nao_confirma_ausencia_e_b3_continua(self):
        class PapelVazio:
            def history(self, **kwargs):
                return pd.DataFrame()
        b3 = Mock(return_value=[])
        with patch("services.proventos_eventos.time.sleep"):
            resultado = coletar_proventos_eventos(
                limite_por_classe=1, pausa_segundos=0,
                planilha=Planilha([]), session_factory=lambda: Sessao([]),
                ticker_factory=lambda _: PapelVazio(), hoje=date(2026, 12, 31),
                b3_fetcher=b3)
        b3.assert_called_once_with("BBAS3")
        self.assertEqual(0, resultado["sem_eventos"])
        self.assertEqual(1, resultado["sem_eventos_inconclusivos"])
        self.assertEqual("HISTORICO_VAZIO", resultado["falhas"][0]["causa"])

    def test_erros_b3_por_identidade_e_404_nao_abrem_circuito(self):
        planilha = Planilha([])
        planilha.abas["BD_Acoes"] = Aba([["TICKER"]] + [[f"AAA{i}3"] for i in range(6)], [])
        chamadas = []
        def fetcher(ticker):
            chamadas.append(ticker)
            if len(chamadas) <= 3:
                resposta = requests.Response()
                resposta.status_code = 404
                raise requests.HTTPError(response=resposta)
            if len(chamadas) <= 5:
                raise IdentidadeB3NaoResolvida("B3_ISIN_NAO_RESOLVIDO")
            return []
        resultado = coletar_proventos_eventos(
            limite_por_classe=6, pausa_segundos=0, planilha=planilha,
            session_factory=lambda: Sessao([]), ticker_factory=lambda _: Papel(),
            hoje=date(2026, 12, 31), b3_fetcher=fetcher)
        self.assertEqual(6, len(chamadas))
        self.assertEqual(0, resultado["b3_pulada_apos_falhas"])
        self.assertEqual(404, resultado["falhas"][0]["http_status"])
        self.assertEqual("IDENTIDADE_B3_NAO_RESOLVIDA", resultado["falhas"][3]["erro"])

    def test_b3_429_interrompe_chamadas_mas_preserva_yahoo(self):
        planilha = Planilha([])
        planilha.abas["BD_Acoes"] = Aba([["TICKER"], ["AAA3"], ["BBB3"]], [])
        resposta = requests.Response()
        resposta.status_code = 429
        b3 = Mock(side_effect=requests.HTTPError(response=resposta))
        resultado = coletar_proventos_eventos(
            limite_por_classe=2, pausa_segundos=0, planilha=planilha,
            session_factory=lambda: Sessao([]), ticker_factory=lambda _: Papel(),
            hoje=date(2026, 12, 31), b3_fetcher=b3)
        self.assertEqual(1, b3.call_count)
        self.assertEqual(1, resultado["b3_pulada_apos_falhas"])
        self.assertEqual(2, resultado["proventos"])
        self.assertEqual(429, resultado["falhas"][0]["http_status"])


if __name__ == "__main__":
    unittest.main()

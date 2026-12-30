import math
import unittest
from datetime import datetime
from unittest.mock import patch

import pytz

from atualizador_ciclico import executar
from modules.lotes_atualizacao import distribuir_limite
from modules.scraper_acoes import rodar_garimpo_acoes
from modules.scraper_fiis import rodar_garimpo_fiis

FUSO = pytz.timezone("America/Sao_Paulo")
AGORA = FUSO.localize(datetime(2026, 12, 8, 19, 15))


class _Aba:
    def __init__(self, linhas):
        self._linhas = linhas
        self.updates = []

    def get_all_values(self):
        return [list(linha) for linha in self._linhas]

    def append_row(self, valores):
        self._linhas.append(list(valores))

    def update(self, valores, faixa):
        self.updates.append((valores, faixa))
        return True

    def batch_update(self, atualizacoes):
        self.updates.append(atualizacoes)
        return True


class _Planilha:
    def __init__(self, acoes, fiis):
        self._abas = {
            "BD_Acoes": _Aba([["Ticker"]] + [[t] for t in acoes]),
            "BD_FIIs": _Aba([["Ticker"]] + [[t] for t in fiis]),
            "Controle_Robo": _Aba(
                [["chave", "cursor_acoes", "cursor_fiis", "pendentes_acoes", "pendentes_fiis", "atualizado_em"]]
            ),
        }

    def worksheet(self, nome):
        return self._abas[nome]

    def add_worksheet(self, title, rows=10, cols=6):
        aba = _Aba([])
        self._abas[title] = aba
        return aba


class _Relogio:
    def __init__(self, agora=1000.0):
        self.agora = agora

    def __call__(self):
        return self.agora


def _planilha_base():
    acoes = [f"ACAO{i:02d}" for i in range(97)]
    fiis = [f"FII{i:02d}" for i in range(34)]
    return _Planilha(acoes, fiis)


class OrcamentoPorFaseTests(unittest.TestCase):
    def test_fiis_recebem_fatia_e_acoes_recebem_o_prazo_cheio(self):
        planilha = _planilha_base()
        relogio = _Relogio(1000.0)
        chamadas = {}

        def falso_fiis(*args, **kwargs):
            chamadas["fiis"] = kwargs.get("prazo_monotonic")
            return [], {"tentados": [], "falhas": []}, planilha.worksheet("BD_FIIs")

        def falso_acoes(*args, **kwargs):
            chamadas["acoes"] = kwargs.get("prazo_monotonic")
            return [], {"tentados": [], "falhas": []}, planilha.worksheet("BD_Acoes")

        with (
            patch("atualizador_ciclico.rodar_garimpo_fiis", side_effect=falso_fiis),
            patch("atualizador_ciclico.rodar_garimpo_acoes", side_effect=falso_acoes),
            patch("services.historico_operacional.iniciar_evento", return_value=1),
            patch("services.historico_operacional.registrar_resultado"),
            patch("services.historico_operacional.concluir_evento"),
        ):
            saida = executar(
                limite_total=30, orcamento_segundos=540, pausa_segundos=0,
                planilha=planilha, clock=relogio, sleep=lambda s: None,
            )

        # Lote 22 ações + 8 FIIs: FIIs ganham 8/30 do orçamento (144s) e as
        # ações ganham o ciclo inteiro (540s), sem depender do que os FIIs gastaram.
        self.assertEqual(chamadas["fiis"], 1000.0 + 540 * 8 / 30)
        self.assertEqual(chamadas["acoes"], 1000.0 + 540)
        self.assertIn("duracao_fiis_segundos", saida)
        self.assertIn("duracao_acoes_segundos", saida)

    def test_acoes_ainda_sao_chamadas_quando_fiis_estouram_a_fatia(self):
        """Regressão da noturna de 08/12: FIIs estouraram o prazo e 0 ações foram tentadas."""
        planilha = _planilha_base()
        relogio = _Relogio(1000.0)
        chamadas = {}

        def falso_fiis(*args, **kwargs):
            # Simula a varredura de FIIs consumindo 300s — além da fatia de
            # 144s, mas dentro do orçamento total de 540s.
            relogio.agora = 1300.0
            chamadas["fiis"] = kwargs.get("prazo_monotonic")
            return [], {"tentados": [], "falhas": []}, planilha.worksheet("BD_FIIs")

        def falso_acoes(*args, **kwargs):
            chamadas["acoes"] = kwargs.get("prazo_monotonic")
            return [], {"tentados": [], "falhas": []}, planilha.worksheet("BD_Acoes")

        with (
            patch("atualizador_ciclico.rodar_garimpo_fiis", side_effect=falso_fiis),
            patch("atualizador_ciclico.rodar_garimpo_acoes", side_effect=falso_acoes),
            patch("services.historico_operacional.iniciar_evento", return_value=1),
            patch("services.historico_operacional.registrar_resultado"),
            patch("services.historico_operacional.concluir_evento"),
        ):
            executar(
                limite_total=30, orcamento_segundos=540, pausa_segundos=0,
                planilha=planilha, clock=relogio, sleep=lambda s: None,
            )

        self.assertIn("acoes", chamadas)
        self.assertEqual(chamadas["acoes"], 1000.0 + 540)

    def test_falha_rapida_fiis_com_prazo_estourado(self):
        planilha = _planilha_base()
        with patch(
            "modules.scraper_fiis.get_request_with_retry",
            side_effect=AssertionError("rede nao deve ser chamada com prazo estourado"),
        ):
            atualizacoes, digest, aba = rodar_garimpo_fiis(
                planilha, AGORA, "08/12 19:15", FUSO,
                tickers_lote=["FII00"], prazo_monotonic=100.0,
                clock=lambda: 200.0, sleep=lambda s: None,
            )
        self.assertEqual(atualizacoes, [])
        self.assertEqual(digest["tickers"], [])

    def test_falha_rapida_acoes_com_prazo_estourado(self):
        planilha = _planilha_base()
        with patch(
            "modules.scraper_acoes.get_request_with_retry",
            side_effect=AssertionError("rede nao deve ser chamada com prazo estourado"),
        ):
            atualizacoes, digest, aba = rodar_garimpo_acoes(
                planilha, AGORA, "08/12 19:15", FUSO,
                tickers_lote=["ACAO00"], prazo_monotonic=100.0,
                clock=lambda: 200.0, sleep=lambda s: None,
            )
        self.assertEqual(atualizacoes, [])
        self.assertEqual(digest["tickers"], [])

    def test_limite_20_cobre_base_em_sete_ciclos(self):
        acoes, fiis = distribuir_limite(20, 97, 34)
        self.assertEqual((acoes, fiis), (15, 5))
        self.assertEqual(acoes + fiis, 20)
        self.assertEqual(math.ceil(97 / acoes), 7)
        self.assertEqual(math.ceil(34 / fiis), 7)


class FundamentusIndisponivelTests(unittest.TestCase):
    """Regressão de 14/12/2026: timeout do Fundamentus às 10h e 16h fez a
    varredura entregar só MXRF11 com P/VP/DY N/D e nenhuma ação, sem avisar
    que a fonte estava fora do ar."""

    def test_fiis_avisam_e_usam_indicadores_da_ultima_coleta(self):
        linha = ["MXRF11", "Papel", "Recebíveis", "8,59", "", "0,93", "0,137"]
        linha += [""] * 11
        planilha = _Planilha([], [])
        planilha._abas["BD_FIIs"] = _Aba([["Ticker"], linha])
        with (
            patch(
                "modules.scraper_fiis.get_request_with_retry",
                side_effect=TimeoutError("connect timeout"),
            ),
            patch(
                "modules.scraper_fiis.obter_carteira_popular",
                return_value=["MXRF11"],
            ),
            patch("modules.scraper_fiis.yf.Ticker") as ticker_yf,
            patch(
                "services.taxonomia_fiis_automatica."
                "_tickers_manualmente_bloqueados",
                return_value=set(),
            ),
        ):
            ticker_yf.return_value.info = {"currentPrice": 8.53}
            _atualizacoes, digest, _aba = rodar_garimpo_fiis(
                planilha, AGORA, "14/12 16:00", FUSO, sleep=lambda s: None,
            )
        self.assertTrue(digest["fundamentus_indisponivel"])
        self.assertIn("Fundamentus indisponível", digest["texto"])
        self.assertIn("P/VP: 0.93", digest["texto"])
        self.assertNotIn("N/D", digest["texto"])

    def test_acoes_sem_fila_avisam_em_vez_de_silencio(self):
        planilha = _planilha_base()
        with (
            patch(
                "modules.scraper_acoes.get_request_with_retry",
                side_effect=TimeoutError("connect timeout"),
            ),
            patch(
                "modules.scraper_acoes.obter_carteira_popular",
                return_value=[],
            ),
        ):
            atualizacoes, digest, _aba = rodar_garimpo_acoes(
                planilha, AGORA, "14/12 16:00", FUSO, sleep=lambda s: None,
            )
        self.assertEqual(atualizacoes, [])
        self.assertTrue(digest["fundamentus_indisponivel"])
        self.assertIn("Fundamentus indisponível", digest["texto"])


def _html_fundamentus_acoes(linhas):
    """linhas: (ticker, cotacao) em texto BR; demais colunas fixas."""
    corpo = "".join(
        f"<tr><td>{ticker}</td><td>{cotacao}</td><td>6,0</td><td>1,00</td>"
        "<td>8,0</td><td>15,0</td><td>10.000.000</td></tr>"
        for ticker, cotacao in linhas)
    return ("<table><tr><th>Papel</th><th>Cotação</th><th>P/L</th>"
            "<th>P/VP</th><th>Div.Yield</th><th>ROE</th>"
            f"<th>Liq.2meses</th></tr>{corpo}</table>")


class CarimboColetaAcoesTests(unittest.TestCase):
    """Regressão de 16/12/2026: RAIZ55 entrou na BD_Acoes mas não está
    no Fundamentus; o carimbo AG só saía com fundamentus_ok, então a
    auditoria da noturna a acusava ausente toda noite. AG é *última
    coleta de mercado* (preço válido de qualquer fonte), como a coluna
    R dos FIIs — e ausência de preço nunca carimba."""

    def _rodar_lote(self, ticker, html, info_yahoo, referencia=None):
        planilha = _Planilha([ticker], [])
        resposta = type("Resposta", (), {"text": html})()
        with (
            patch("modules.scraper_acoes.get_request_with_retry",
                  return_value=resposta),
            patch("modules.scraper_acoes.obter_carteira_popular",
                  return_value=[]),
            patch("modules.scraper_acoes.yf.Ticker") as ticker_yf,
            patch("modules.scraper_acoes.precisa_buscar_nome",
                  return_value=False),
            patch("modules.scraper_acoes.nome_empresa", return_value=None),
            patch("services.oportunidades_auditaveis."
                  "registrar_acoes_dataframe"),
            patch("services.capital_yahoo.observar", return_value=None),
            patch("modules.scraper_acoes.buscar_referencia_unitaria",
                  return_value=referencia),
        ):
            ticker_yf.return_value.info = info_yahoo
            atualizacoes, digest, _aba = rodar_garimpo_acoes(
                planilha, AGORA, "08/12 19:15", FUSO,
                tickers_lote=[ticker], sleep=lambda s: None,
            )
        celulas = {u["range"]: u["values"][0][0] for u in atualizacoes}
        self.assertEqual(digest["falhas"], [])
        return celulas

    def test_preco_yahoo_sem_fundamentus_carimba_ag(self):
        # Fundamentus responde, mas RAIZ55 não está na tabela dele.
        # O preço pelo lote do Yahoo tem unidade confirmada pela
        # referência canônica simulada; só assim AG é carimbado.
        from services.unidade_cotacao import ReferenciaUnitaria

        celulas = self._rodar_lote(
            "RAIZ55",
            _html_fundamentus_acoes([("PETR4", "38,50")]),
            {"currentPrice": 13.90},
            ReferenciaUnitaria(0.139, AGORA.date(), "COTAHIST"),
        )
        self.assertAlmostEqual(celulas["C2"], 0.139)
        self.assertEqual(celulas["AG2"], "OK 08/12 19:15")

    def test_sem_preco_nao_carimba_mesmo_com_fundamentus_ok(self):
        # Ticker está no Fundamentus (fundamentus_ok) mas sem cotação
        # válida e Yahoo também sem preço: nada de carimbo de sucesso.
        celulas = self._rodar_lote(
            "PETR4",
            _html_fundamentus_acoes([("PETR4", "0,00")]),
            {},
        )
        self.assertNotIn("C2", celulas)
        self.assertNotIn("AG2", celulas)

    def test_preco_fundamentus_sem_yahoo_carimba_ag(self):
        celulas = self._rodar_lote(
            "PETR4",
            _html_fundamentus_acoes([("PETR4", "38,50")]),
            {},
        )
        self.assertEqual(celulas["C2"], 38.50)
        self.assertEqual(celulas["AG2"], "OK 08/12 19:15")


if __name__ == "__main__":
    unittest.main()


class TrocaTickerFiiTests(unittest.TestCase):
    def _rodar(self, info, tickers):
        planilha = _Planilha([], ["CVBI11", "HSRE11", "BTRU11", "MXRF11"])
        with (
            patch("modules.scraper_fiis.get_request_with_retry", side_effect=TimeoutError()),
            patch("modules.scraper_fiis.obter_carteira_popular", return_value=[]),
            patch("modules.scraper_fiis.rotulo_ticker", side_effect=lambda t, _tipo: t),
            patch("services.reconciliacao_planilha.buscar_orfaos",
                  return_value={"orfaos": [], "sem_cotacao": [], "erro": None}),
            patch("modules.scraper_fiis.yf.Ticker") as yf,
            patch("services.taxonomia_fiis_automatica._tickers_manualmente_bloqueados",
                  return_value=set()),
        ):
            yf.return_value.info = info
            updates, digest, _aba = rodar_garimpo_fiis(
                planilha, AGORA, "08/12 19:15", FUSO,
                tickers_lote=tickers, sleep=lambda s: None,
            )
            chamados = [c.args[0] for c in yf.call_args_list]
        return {u["range"]: u["values"][0][0] for u in updates}, digest, chamados

    def test_sucessor_novo_so_entra_com_preco_e_nao_reescreve_historico(self):
        updates, digest, chamados = self._rodar(
            {"currentPrice": 85.0}, ["CVBI11", "HSRE11", "BTRU11"])
        self.assertEqual(chamados, ["PCIP11.SA", "BTRU11.SA"])
        self.assertEqual(updates["A6"], "PCIP11")
        self.assertEqual(updates["R6"], "OK 08/12 19:15")
        self.assertEqual(updates["R4"], "OK 08/12 19:15")
        self.assertNotIn("A2", updates)
        self.assertNotIn("A3", updates)
        self.assertNotIn("R2", updates)
        self.assertNotIn("R3", updates)
        self.assertEqual(digest["falhas"], [])

    def test_sem_lote_inclui_sucessor_pendente(self):
        updates, digest, chamados = self._rodar({"currentPrice": 85.0}, None)
        self.assertEqual(chamados, ["PCIP11.SA"])
        self.assertEqual(updates["A6"], "PCIP11")
        self.assertEqual(digest["falhas"], [])

    def test_sem_preco_nao_cria_linha_falsa(self):
        updates, digest, chamados = self._rodar({}, ["CVBI11"])
        self.assertEqual(chamados, ["PCIP11.SA"])
        self.assertEqual(updates, {})
        self.assertEqual(digest["falhas"], ["PCIP11"])

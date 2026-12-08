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


if __name__ == "__main__":
    unittest.main()

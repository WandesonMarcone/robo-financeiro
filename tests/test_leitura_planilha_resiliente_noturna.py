"""Regressão da noturna de 17/12/2026 (run backup 50201514340).

O ciclo 2/8 caiu inteiro num ``requests.ConnectionError``
(RemoteDisconnected) em ``aba_base.get_all_values()``
(modules/scraper_acoes.py), sem nenhuma retentativa: a planilha estava
saudável, os demais ciclos continuaram, mas aquele lote não coletou
nada. As leituras críticas da noturna (ações/FIIs) agora repetem erros
transitórios de conexão com backoff curto, sem mascarar erro
permanente e sem dormir além do prazo do lote.
"""
import unittest
from datetime import date, datetime
from http.client import RemoteDisconnected
from unittest.mock import patch

import pytz

from modules.resiliencia_planilha import executar_com_retentativa

FUSO = pytz.timezone("America/Sao_Paulo")
AGORA = FUSO.localize(datetime(2026, 12, 17, 22, 29))


class _ErroHttp(Exception):
    """Imita gspread.exceptions.APIError (response.status_code)."""

    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = type("R", (), {"status_code": status})()


class _AbaInstavel:
    def __init__(self, linhas, falhas=0, erro=None):
        self.linhas = linhas
        self.falhas = falhas
        self.erro = erro or RemoteDisconnected(
            "Remote end closed connection without response")
        self.chamadas = 0

    def get_all_values(self):
        self.chamadas += 1
        if self.chamadas <= self.falhas:
            raise self.erro
        return [list(linha) for linha in self.linhas]


class _Planilha:
    def __init__(self, abas):
        self._abas = abas

    def worksheet(self, nome):
        return self._abas[nome]


class RetentativaLeituraTests(unittest.TestCase):
    def test_remote_disconnected_na_primeira_e_sucesso_na_segunda(self):
        aba = _AbaInstavel([["Ticker"], ["PETR4"]], falhas=1)
        pausas = []

        linhas = executar_com_retentativa(
            aba.get_all_values, "Leitura da aba BD_Acoes",
            sleep=pausas.append,
        )

        self.assertEqual(linhas, [["Ticker"], ["PETR4"]])
        self.assertEqual(aba.chamadas, 2)
        self.assertEqual(pausas, [2])

    def test_falha_apos_esgotar_tentativas(self):
        aba = _AbaInstavel([["Ticker"]], falhas=10)
        pausas = []

        with self.assertRaises(RemoteDisconnected):
            executar_com_retentativa(
                aba.get_all_values, "Leitura da aba BD_Acoes",
                sleep=pausas.append,
            )

        # 4 tentativas no total, backoff curto 2s/4s/8s (14s no pior
        # caso, dentro do orçamento de 540s do lote).
        self.assertEqual(aba.chamadas, 4)
        self.assertEqual(pausas, [2, 4, 8])

    def test_erro_permanente_nao_retenta(self):
        for status in (403, 404):
            with self.subTest(status=status):
                aba = _AbaInstavel([["Ticker"]], falhas=10,
                                   erro=_ErroHttp(status))
                pausas = []
                with self.assertRaises(_ErroHttp):
                    executar_com_retentativa(
                        aba.get_all_values, "Leitura da aba BD_Acoes",
                        sleep=pausas.append,
                    )
                self.assertEqual(aba.chamadas, 1)
                self.assertEqual(pausas, [])

    def test_http_503_transitorio_retenta(self):
        aba = _AbaInstavel([["Ticker"]], falhas=2, erro=_ErroHttp(503))
        pausas = []

        linhas = executar_com_retentativa(
            aba.get_all_values, "Leitura da aba BD_FIIs",
            sleep=pausas.append,
        )

        self.assertEqual(linhas, [["Ticker"]])
        self.assertEqual(aba.chamadas, 3)
        self.assertEqual(pausas, [2, 4])

    def test_nao_dorme_alem_do_prazo_do_lote(self):
        aba = _AbaInstavel([["Ticker"]], falhas=10)
        pausas = []

        # Prazo a 1s: a espera de 2s cruzaria o orçamento do lote, o
        # erro original sobe sem dormir e sem nova tentativa.
        with self.assertRaises(RemoteDisconnected):
            executar_com_retentativa(
                aba.get_all_values, "Leitura da aba BD_Acoes",
                sleep=pausas.append,
                prazo_monotonic=1001.0, clock=lambda: 1000.0,
            )

        self.assertEqual(aba.chamadas, 1)
        self.assertEqual(pausas, [])


class GarimpoResilienteTests(unittest.TestCase):
    """O caminho exato do incidente: garimpo + Fundamentus fora do ar."""

    def test_acoes_remote_disconnected_na_leitura_e_recupera(self):
        from modules.scraper_acoes import rodar_garimpo_acoes

        aba = _AbaInstavel([["Ticker"], ["PETR4"], ["VALE3"]], falhas=1)
        planilha = _Planilha({"BD_Acoes": aba})
        pausas = []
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
            atualizacoes, digest, destino = rodar_garimpo_acoes(
                planilha, AGORA, "17/12 22:29", FUSO,
                tickers_lote=[], sleep=pausas.append,
            )

        self.assertEqual(atualizacoes, [])
        self.assertIs(destino, aba)
        self.assertEqual(aba.chamadas, 2)
        self.assertEqual(pausas, [2])
        self.assertTrue(digest["fundamentus_indisponivel"])

    def test_fiis_remote_disconnected_na_leitura_e_recupera(self):
        from modules.scraper_fiis import rodar_garimpo_fiis

        aba = _AbaInstavel([["Ticker"], ["MXRF11"]], falhas=1)
        planilha = _Planilha({"BD_FIIs": aba})
        pausas = []
        with (
            patch(
                "modules.scraper_fiis.get_request_with_retry",
                side_effect=TimeoutError("connect timeout"),
            ),
            patch(
                "modules.scraper_fiis.obter_carteira_popular",
                return_value=[],
            ),
        ):
            atualizacoes, digest, destino = rodar_garimpo_fiis(
                planilha, AGORA, "17/12 22:29", FUSO,
                tickers_lote=[], sleep=pausas.append,
            )

        self.assertEqual(atualizacoes, [])
        self.assertIs(destino, aba)
        self.assertEqual(aba.chamadas, 2)
        self.assertEqual(pausas, [2])
        self.assertTrue(digest["fundamentus_indisponivel"])


class PlanejamentoEAuditoriaResilientesTests(unittest.TestCase):
    def test_planejar_recupera_de_remote_disconnected(self):
        from scripts.planejar_ciclo_noturno import planejar

        aba_acoes = _AbaInstavel(
            [["Ticker"]] + [[f"ACAO{i:02d}"] for i in range(30)], falhas=1)
        aba_fiis = _AbaInstavel(
            [["Ticker"]] + [[f"FII{i:02d}"] for i in range(10)], falhas=1)
        planilha = _Planilha({"BD_Acoes": aba_acoes, "BD_FIIs": aba_fiis})
        pausas = []

        resultado = planejar(20, planilha=planilha, sleep=pausas.append)

        self.assertEqual(resultado["acoes"], 30)
        self.assertEqual(resultado["fiis"], 10)
        self.assertEqual(aba_acoes.chamadas, 2)
        self.assertEqual(aba_fiis.chamadas, 2)
        self.assertEqual(pausas, [2, 2])

    def test_auditoria_recupera_de_remote_disconnected(self):
        from scripts.auditar_cobertura_noturna import executar

        linha_acao = ["PETR4"] + [""] * 31 + ["OK 17/12 22:40"]
        linha_fii = ["MXRF11"] + [""] * 16 + ["OK 17/12 22:40"]
        aba_acoes = _AbaInstavel([["Ticker"], linha_acao], falhas=1)
        aba_fiis = _AbaInstavel([["Ticker"], linha_fii], falhas=1)
        planilha = _Planilha({"BD_Acoes": aba_acoes, "BD_FIIs": aba_fiis})
        pausas = []

        resultado = executar(
            referencia=date(2026, 12, 17), planilha=planilha,
            sleep=pausas.append,
        )

        self.assertTrue(resultado["ok"])
        self.assertEqual(aba_acoes.chamadas, 2)
        self.assertEqual(aba_fiis.chamadas, 2)
        self.assertEqual(pausas, [2, 2])


if __name__ == "__main__":
    unittest.main()

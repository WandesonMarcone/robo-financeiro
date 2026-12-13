"""Regressão: fila vazia não é indisponibilidade no workflow Fundamentos.

Em 11/12/2026 três execuções disparadas por push na main falharam no
passo de coleta (runs 48758938193, 48760839985 e 48768428547): com todos
os ativos recentes, a fila completa selecionava ninguém, sucessos era 0
e o modo --automatico levantava SystemExit("fila_fundamentos_sem_sucessos").
Só o modo --novos tratava selecionados vazio como sucesso silencioso.

Estes testes fixam os dois lados: sem selecionados, qualquer modo
automático termina com sucesso e sem relatório; com selecionados e
sucessos=0, continua failure (indisponibilidade real).
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import scripts.coletar_fundamentos_valuation as script


def _resultado(selecionados, sucessos):
    return {
        "universo": 119,
        "lotes_executados": 1,
        "selecionados": selecionados,
        "processados": [],
        "falhas": list(selecionados) if not sucessos else [],
        "sucessos": sucessos,
        "progresso": {},
    }


class TestFilaVaziaFundamentos(unittest.TestCase):
    def _rodar(self, argv, resultado):
        """Roda main() com a fila mockada, em diretório temporário."""
        saida = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            anterior = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(
                    script, "executar_fila_em_lotes", return_value=resultado
                ), redirect_stdout(saida):
                    with self.assertRaises(SystemExit) as ctx:
                        script.main(argv)
                relatorio = Path(tmp, "resultado-fundamentos.json").exists()
            finally:
                os.chdir(anterior)
        return ctx.exception.code, relatorio, saida.getvalue()

    def test_automatico_fila_vazia_e_sucesso_silencioso(self):
        codigo, relatorio, saida = self._rodar(
            ["--automatico", "--limite", "10", "--lotes", "12"],
            _resultado([], 0),
        )
        self.assertEqual(codigo, 0)
        self.assertFalse(relatorio)  # sem relatório, sem Telegram
        self.assertTrue(json.loads(saida)["fila_vazia"])

    def test_novos_fila_vazia_continua_sucesso_silencioso(self):
        codigo, relatorio, _saida = self._rodar(
            ["--novos", "--limite", "10", "--lotes", "12"],
            _resultado([], 0),
        )
        self.assertEqual(codigo, 0)
        self.assertFalse(relatorio)

    def test_automatico_com_selecionados_sem_sucesso_continua_falha(self):
        codigo, relatorio, _saida = self._rodar(
            ["--automatico", "--limite", "10", "--lotes", "12"],
            _resultado(["PETR4", "VALE3"], 0),
        )
        self.assertEqual(codigo, "fila_fundamentos_sem_sucessos")
        self.assertTrue(relatorio)  # relatório da rodada é preservado

    def test_novos_com_selecionados_sem_sucesso_continua_falha(self):
        codigo, relatorio, _saida = self._rodar(
            ["--novos", "--limite", "10", "--lotes", "12"],
            _resultado(["NOVA3"], 0),
        )
        self.assertEqual(codigo, "fila_fundamentos_sem_sucessos")
        self.assertTrue(relatorio)

    def test_automatico_com_sucesso_termina_bem_com_relatorio(self):
        codigo, relatorio, _saida = self._rodar(
            ["--automatico", "--limite", "10", "--lotes", "12"],
            _resultado(["PETR4"], 1),
        )
        self.assertEqual(codigo, 0)
        self.assertTrue(relatorio)

    def test_executar_fila_em_lotes_com_fila_vazia(self):
        # Causa raiz documentada: fila vazia devolve selecionados=[] e
        # sucessos=0 já no primeiro lote, sem processar ninguém.
        vazio = {
            "universo": 119,
            "selecionados": [],
            "processados": [],
            "falhas": [],
            "sucessos": 0,
            "progresso": {},
        }
        with patch(
            "services.fila_fundamentos_acoes.executar_fila", return_value=vazio
        ) as executar:
            agregado = script.executar_fila_em_lotes(limite=10, lotes=12)
        executar.assert_called_once()
        self.assertEqual(agregado["selecionados"], [])
        self.assertEqual(agregado["sucessos"], 0)
        self.assertEqual(agregado["lotes_executados"], 1)


if __name__ == "__main__":
    unittest.main()

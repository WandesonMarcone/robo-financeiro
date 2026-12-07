"""Testes do backfill da extração gerencial (scripts/extrair_gerencial_fiis).

A IA é sempre mockada — nenhum teste chama provedor real nem escreve em
Sheets/Neon de produção. A sessão do banco e a planilha são falsas.
"""
import unittest
from unittest import mock

from scripts.extrair_gerencial_fiis import executar
from services.extracao_gerencial_fiis import AVISO_PAPEL


class FakeCelula:
    def __init__(self, value):
        self.value = value


class FakeAba:
    def __init__(self, tickers, valores):
        self._tickers = tickers
        self._valores = dict(valores)
        self.updates = []
        self.logs = []

    def col_values(self, col):
        return ["Ticker"] + self._tickers

    def cell(self, linha, coluna):
        return FakeCelula(self._valores.get((linha, coluna)))

    def batch_update(self, atualizacoes):
        self.updates.extend(atualizacoes)
        for item in atualizacoes:
            coluna = item["range"][0]
            linha = int(item["range"][1:])
            self._valores[(linha, {"K": 11, "L": 12, "J": 10, "H": 8}[coluna])] = item["values"][0][0]

    def append_row(self, linha):
        self.logs.append(linha)


class FakePlanilha:
    def __init__(self, tickers, valores):
        self._aba = FakeAba(tickers, valores)

    def worksheet(self, nome):
        return self._aba


class FakeDoc:
    def __init__(self, ticker, id_b3):
        self.ativo = mock.Mock(ticker=ticker)
        self.resumo_ia = None
        self.id_b3 = id_b3
        self.texto_extraido = (
            "Relatório Gerencial MXRF11 outubro de 2026. Fundo imobiliário "
            "de papel: CRIs 73,5% da carteira."
        )
        self.tipo_documento = "Relatório Gerencial"
        self.url_pdf = "https://exemplo.test/mxrf"


def _sessao_com_docs(docs):
    consulta = mock.Mock()
    for metodo in ("join", "filter", "order_by", "limit"):
        getattr(consulta, metodo).return_value = consulta
    consulta.all.return_value = list(docs)
    sessao = mock.Mock()
    sessao.query.return_value = consulta
    return sessao


class TestBackfillFundoPapel(unittest.TestCase):
    def test_backfill_pula_papel_sem_ia(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 2): "Papel", (2, 11): "Pendente de IA", (2, 10): "Pendente de IA"},
        )
        sessao = _sessao_com_docs([FakeDoc("MXRF11", "555")])
        dupla = mock.Mock(side_effect=AssertionError("IA não deve ser chamada"))
        with mock.patch("scripts.extrair_gerencial_fiis.SessionDB", return_value=sessao), \
             mock.patch("scripts.extrair_gerencial_fiis._abrir_planilha", return_value=planilha), \
             mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            resumo = executar(ticker="MXRF11", limite=5)
        dupla.assert_not_called()
        self.assertEqual(resumo["ignorados_papel"], 1)
        self.assertEqual(resumo["processados"], 1)
        self.assertEqual(resumo["gravados"], 0)
        self.assertEqual(resumo["itens"][0]["status"], "FUNDO_PAPEL")
        self.assertEqual(planilha._aba._valores[(2, 11)], AVISO_PAPEL)
        self.assertEqual(planilha._aba._valores[(2, 10)], AVISO_PAPEL)

    def test_backfill_sem_planilha_extrai_papel_por_fail_open(self):
        # Sem planilha não há como saber o tipo: extrai normalmente.
        sessao = _sessao_com_docs([FakeDoc("MXRF11", "555")])
        payload = (
            '{"walt_anos": null, "alavancagem_pct": null, "inquilinos": [], '
            '"vacancia_fisica_pct": null, "vacancia_financeira_pct": null, '
            '"prazo_medio_carteira_cri_anos": 3.8, "fundo_papel": true, '
            '"data_referencia": "2026-10-31", "evidencias": [], '
            '"campos_nao_informados": ["walt_anos"], "observacao": ""}'
        )
        dupla = mock.Mock(return_value=((payload, "groq", "m1"), (payload, "openrouter", "m2")))
        with mock.patch("scripts.extrair_gerencial_fiis.SessionDB", return_value=sessao), \
             mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            resumo = executar(ticker="MXRF11", limite=5, com_planilha=False, com_neon=False)
        dupla.assert_called()
        self.assertEqual(resumo["ignorados_papel"], 0)
        self.assertEqual(resumo["itens"][0]["status"], "CONCORDANTE")


if __name__ == "__main__":
    unittest.main()

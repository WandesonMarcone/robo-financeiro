"""Testes do backfill da extração gerencial (scripts/extrair_gerencial_fiis).

A IA é sempre mockada — nenhum teste chama provedor real nem escreve em
Sheets/Neon de produção. A sessão do banco e a planilha são falsas.
"""
import json
import unittest
from unittest import mock

from scripts.extrair_gerencial_fiis import executar
from services.extracao_gerencial_fiis import AVISO_PAPEL, AVISO_SEM_DADO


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


def _json_alavancagem(**campos):
    base = {
        "alavancagem_pct": None,
        "data_referencia": "2026-10-31",
        "evidencias": [],
        "campos_nao_informados": [],
        "observacao": "",
    }
    base.update(campos)
    return json.dumps(base, ensure_ascii=False)


def _dupla_reduzida(json_str):
    """Mock da dupla IA que FALHA se o prompt pedir mais que alavancagem."""
    def _chamar(prompt, **kwargs):
        assert "alavancagem_pct" in prompt, "prompt reduzido deve pedir alavancagem"
        # O prompt pode CITAR os campos para dizer que NÃO devem ser
        # extraídos; o que não pode é pedi-los como campos do JSON.
        for proibido in ('"walt_anos"', '"inquilinos"', '"vacancia_fisica_pct"',
                         '"vacancia_financeira_pct"'):
            assert proibido not in prompt, f"prompt reduzido não deve pedir {proibido}"
        return ((json_str, "groq", "m1"), (json_str, "openrouter", "m2"))
    return mock.Mock(side_effect=_chamar)


class TestBackfillFundoPapel(unittest.TestCase):
    def test_backfill_papel_extracao_parcial_so_alavancagem(self):
        # Fundo de papel não é ignorado inteiro: WALT/inquilinos/vacância
        # são pulados sem IA e só a alavancagem é extraída.
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 2): "Papel", (2, 11): "Pendente de IA", (2, 10): "Pendente de IA",
             (2, 12): "Pendente de IA"},
        )
        doc = FakeDoc("MXRF11", "555")
        doc.texto_extraido = (
            "Relatório Gerencial MXRF11 outubro de 2026. Fundo imobiliário "
            "de papel: CRIs 73,5% da carteira. "
            "Alavancagem de 15,2% do patrimônio líquido."
        )
        sessao = _sessao_com_docs([doc])
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch("scripts.extrair_gerencial_fiis.SessionDB", return_value=sessao), \
             mock.patch("scripts.extrair_gerencial_fiis._abrir_planilha", return_value=planilha), \
             mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)) as dupla:
            resumo = executar(ticker="MXRF11", limite=5)
        dupla.assert_called_once()
        self.assertEqual(resumo["papel_parcial"], 1)
        self.assertEqual(resumo["papel_alavancagem_extraida"], 1)
        self.assertEqual(resumo["processados"], 1)
        self.assertEqual(resumo["gravados"], 1)
        self.assertNotIn("ignorados_papel", resumo)
        self.assertEqual(resumo["itens"][0]["status"], "FUNDO_PAPEL")
        self.assertEqual(planilha._aba._valores[(2, 11)], AVISO_PAPEL)
        self.assertEqual(planilha._aba._valores[(2, 10)], AVISO_PAPEL)
        self.assertEqual(planilha._aba._valores[(2, 12)], "15,2%")

    def test_backfill_papel_sem_alavancagem(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 2): "Papel", (2, 11): "Pendente de IA", (2, 10): "Pendente de IA",
             (2, 12): "Pendente de IA"},
        )
        sessao = _sessao_com_docs([FakeDoc("MXRF11", "555")])
        payload = _json_alavancagem(
            alavancagem_pct=None, campos_nao_informados=["alavancagem_pct"],
        )
        with mock.patch("scripts.extrair_gerencial_fiis.SessionDB", return_value=sessao), \
             mock.patch("scripts.extrair_gerencial_fiis._abrir_planilha", return_value=planilha), \
             mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)):
            resumo = executar(ticker="MXRF11", limite=5)
        self.assertEqual(resumo["papel_parcial"], 1)
        self.assertEqual(resumo["papel_alavancagem_extraida"], 0)
        self.assertEqual(resumo["itens"][0]["status"], "FUNDO_PAPEL")
        self.assertEqual(planilha._aba._valores[(2, 11)], AVISO_PAPEL)
        self.assertEqual(planilha._aba._valores[(2, 10)], AVISO_PAPEL)
        self.assertEqual(planilha._aba._valores[(2, 12)], AVISO_SEM_DADO)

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
        self.assertEqual(resumo["papel_parcial"], 0)
        self.assertEqual(resumo["papel_alavancagem_extraida"], 0)
        self.assertEqual(resumo["itens"][0]["status"], "CONCORDANTE")


if __name__ == "__main__":
    unittest.main()

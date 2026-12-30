"""Regressão das colunas N/O e da persistência EOD, sem rede/Neon."""
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch

import pytz
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from modules.eod_snapshots import montar_payloads_acoes
from modules.indicadores_endividamento import divida_liquida_ebit_fundamentus
from modules.scraper_acoes import rodar_garimpo_acoes
from pipeline_dados.banco_dados import Ativo, Base, TipoAtivo
from pipeline_dados.modelos_snapshots import BaseSnapshots, SnapshotAcao, SnapshotFii
from pipeline_dados.repositorio_snapshots import persistir_snapshots

FUSO = pytz.timezone("America/Sao_Paulo")
AGORA = FUSO.localize(datetime(2026, 12, 30, 19, 15))
DIA = date(2026, 12, 30)


def _linha(ticker="VLID3", p_ebit="3,44", ev_ebit="3,76",
           div_ebit="0,32", div_patrim="0,07"):
    linha = [""] * 36
    linha[0] = ticker
    linha[2] = "15,17"
    linha[11:15] = [p_ebit, ev_ebit, div_ebit, div_patrim]
    return linha


def _html(p_ebit, ev_ebit, patr):
    return ("<table><thead><tr><th>Papel</th><th>Cotação</th><th>P/EBIT</th>"
            "<th>EV/EBIT</th><th>Dív.Líq/ Patrim.</th></tr></thead><tbody>"
            f"<tr><td>VLID3</td><td>15,17</td><td>{p_ebit}</td>"
            f"<td>{ev_ebit}</td><td>{patr}</td></tr></tbody></table>")


class EndividamentoTest(unittest.TestCase):
    def test_derivacao_fonte_unica_e_casos_limite(self):
        razao = divida_liquida_ebit_fundamentus
        self.assertEqual(razao("3,44", "3,76"), 0.32)
        self.assertEqual(razao(8, 5), -3)
        self.assertEqual(razao(5, 5), 0)
        self.assertEqual(razao(-5, -3), 2)
        for p, ev in ((None, 5), (5, "N/D"), (0, 5), (5, 0),
                      (float("inf"), 5), (5, float("nan"))):
            with self.subTest(p=p, ev=ev):
                self.assertIsNone(razao(p, ev))

    def _garimpo(self, html):
        planilha = MagicMock()
        planilha.worksheet.return_value.get_all_values.return_value = [
            ["Ticker"], _linha(div_ebit="0,07")]
        with (
            patch("modules.scraper_acoes.get_request_with_retry") as req,
            patch("modules.scraper_acoes.obter_carteira_popular", return_value=[]),
            patch("modules.scraper_acoes.yf.Ticker") as ticker_yf,
            patch("modules.scraper_acoes.precisa_buscar_nome", return_value=False),
            patch("modules.scraper_acoes.nome_empresa", return_value=None),
            patch("services.oportunidades_auditaveis.registrar_acoes_dataframe"),
            patch("services.capital_yahoo.observar", return_value=None),
        ):
            if html is None:
                req.side_effect = TimeoutError("Fundamentus indisponível")
            else:
                req.return_value.text = html
            ticker_yf.return_value.info = {"currentPrice": 15.17}
            atualizacoes, digest, _ = rodar_garimpo_acoes(
                planilha, AGORA, "30/12 19:15", FUSO,
                tickers_lote=["VLID3"], sleep=lambda _: None)
        self.assertEqual(digest["falhas"], [])
        return {u["range"]: u["values"][0][0] for u in atualizacoes}

    def test_garimpo_escreve_n_e_o_distintos(self):
        celulas = self._garimpo(_html("3,44", "3,76", "0,07"))
        self.assertEqual(celulas["N2"], 0.32)
        self.assertEqual(celulas["O2"], 0.07)

    def test_garimpo_limpa_n_quando_nao_tem_ebit(self):
        celulas = self._garimpo(_html("N/D", "3,76", "0,07"))
        self.assertEqual(celulas["N2"], "")
        self.assertEqual(celulas["O2"], 0.07)
        celulas = self._garimpo(None)
        self.assertEqual(celulas["N2"], "")
        self.assertNotIn("O2", celulas)  # ausência não sobrescreve O válido

    def test_garimpo_preserva_zero_legitimo(self):
        celulas = self._garimpo(_html("3,44", "3,44", "0,00"))
        self.assertEqual(celulas["N2"], 0.0)
        self.assertEqual(celulas["O2"], 0.0)

    def test_payload_rejeita_copia_legada_e_nao_inventa_ebit(self):
        linhas = [["Ticker"],
                  _linha(),
                  _linha("PETR4", div_ebit="0,07"),  # N copiava O
                  _linha("VALE3", div_ebit=""),
                  _linha("WEGE3", p_ebit="", div_ebit="0,32"),
                  _linha("ITUB4", p_ebit="3,44", ev_ebit="3,44", div_ebit="0")]
        a, b, c, d, e = montar_payloads_acoes(linhas, AGORA)
        self.assertEqual(a["div_liq_ebit"], 0.32)
        self.assertEqual(a["div_liq_patrimonio"], 0.07)
        for item in (b, c, d):
            self.assertNotIn("div_liq_ebit", item)
            self.assertEqual(item["div_liq_patrimonio"], 0.07)
        self.assertEqual(e["div_liq_ebit"], 0)

    def test_persistencia_eod_insercao_update_e_ausencia(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine, tables=[Ativo.__table__])
        BaseSnapshots.metadata.create_all(
            engine, tables=[SnapshotAcao.__table__, SnapshotFii.__table__])
        with Session(engine) as sessao:
            sessao.add(Ativo(ticker="VLID3", tipo=TipoAtivo.ACAO))
            sessao.commit()

        def persistir(linha):
            payloads = montar_payloads_acoes([["Ticker"], linha], AGORA)
            resumo = persistir_snapshots(
                payloads, [], DIA, session_factory=lambda: Session(engine))
            self.assertEqual(resumo["acoes_gravadas"], 1)
            with Session(engine) as sessao:
                snap = sessao.execute(select(SnapshotAcao)).scalar_one()
                return snap.div_liq_ebit, float(snap.div_liq_patrimonio)

        # Dia nasce com N legado: omissão vira NULL, O é independente.
        self.assertEqual(persistir(_linha(div_ebit="0,07")), (None, 0.07))
        n, o = persistir(_linha())
        self.assertEqual((float(n), o), (0.32, 0.07))
        # Rodada incompleta do mesmo dia não apaga o indicador já válido.
        n, o = persistir(_linha(div_ebit=""))
        self.assertEqual((float(n), o), (0.32, 0.07))


if __name__ == "__main__":
    unittest.main()

"""Regressões do fator de cotação: fonte, referência e caminho da planilha."""
from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch, Mock

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from modules.scraper_acoes import rodar_garimpo_acoes
from modules.eod_snapshots import (
    montar_payloads_acoes, _completar_orfaos, FONTE_COTACAO_EOD,
)
from services.unidade_cotacao import (
    ReferenciaUnitaria,
    buscar_referencia_unitaria,
    validar_unidade,
)


DIA = date(2026, 12, 30)
REF = ReferenciaUnitaria(0.1135, date(2026, 12, 29), "BRAPI_LIST")


class ValidarUnidadeTeste(TestCase):
    def test_fator_documentado_sem_dupla_divisao(self):
        for fonte in ("YAHOO_FINANCE", "FUNDAMENTUS"):
            for bruto, divisor in [(11.35, 100), (0.1135, 1)]:
                with self.subTest(fonte=fonte, bruto=bruto):
                    resultado = validar_unidade("RAIZ55", fonte, bruto, DIA, REF)
                    self.assertAlmostEqual(resultado.preco, 0.1135)
                    self.assertEqual(resultado.divisor, divisor)
                    self.assertEqual(resultado.bruto, bruto)
                    self.assertEqual(resultado.referencia, REF)

    def test_nao_deduz_fator_da_magnitude_nem_do_sufixo(self):
        for ticker, preco in [("PETR4", 11.35), ("NOVO55", 11.35), ("RAIZ4", 0.1135)]:
            resultado = validar_unidade(ticker, "YAHOO_FINANCE", preco, DIA, REF)
            self.assertEqual(resultado.preco, preco)
            self.assertEqual(resultado.divisor, 1)

    def test_falha_fechado_sem_referencia_ou_inconsistente(self):
        for ref in [None, ReferenciaUnitaria(0.139, date(2026, 12, 16), "COTAHIST"),
                    ReferenciaUnitaria(0.139, date(2026, 12, 31), "COTAHIST"),
                    ReferenciaUnitaria(0.139, DIA, "GOOGLE_SHEETS")]:
            self.assertEqual(
                validar_unidade("RAIZ55", "YAHOO_FINANCE", 13.9, DIA, ref).status,
                "SEM_REFERENCIA_RECENTE",
            )
        suspeita = validar_unidade("RAIZ55", "YAHOO_FINANCE", 1.0, DIA, REF)
        self.assertIsNone(suspeita.preco)
        self.assertEqual(suspeita.status, "UNIDADE_INDETERMINADA")
        for preco in [0, -1, float("nan"), None]:
            self.assertEqual(
                validar_unidade("RAIZ55", "YAHOO_FINANCE", preco, DIA, REF).status,
                "SEM_COTACAO",
            )

    def test_referencia_banco_apenas_proprio_instrumento_fonte_e_data_validas(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conexao:
            conexao.execute(text("""
                CREATE TABLE mercado_cotacoes_eod (
                  ticker TEXT, classe TEXT, data_referencia DATE,
                  fechamento NUMERIC, fonte TEXT)
            """))
            conexao.execute(text("""
                INSERT INTO mercado_cotacoes_eod VALUES
                ('RAIZ55','ACAO','2026-12-29',0.1135,'BRAPI_LIST'),
                ('RAIZ55','ACAO','2026-12-30',11.35,'GOOGLE_SHEETS'),
                ('RAIZ55','ACAO','2026-12-31',3,'COTAHIST'),
                ('RAIZ55','FII','2026-12-30',3,'COTAHIST'),
                ('RAIZ4','ACAO','2026-12-30',3,'COTAHIST'),
                ('RAIZ55','ACAO','2026-12-30',0,'COTAHIST')
            """))
        factory = sessionmaker(bind=engine)
        self.assertEqual(buscar_referencia_unitaria("RAIZ55", DIA, factory), REF)
        self.assertIsNone(buscar_referencia_unitaria("RAIZ55", date(2026, 12, 22), factory))
        engine.dispose()


class GarimpoUnidadeTeste(TestCase):
    def rodar(self, ticker, info, referencia):
        aba = Mock()
        aba.get_all_values.return_value = [["Ticker"], [ticker, "", "11,35"]]
        planilha = Mock()
        planilha.worksheet.return_value = aba
        agora = datetime(2026, 12, 30, 19, 20)
        with (
            patch("modules.scraper_acoes.get_request_with_retry", side_effect=TimeoutError()),
            patch("modules.scraper_acoes.obter_carteira_popular", return_value=[]),
            patch("modules.scraper_acoes.yf.Ticker") as yf,
            patch("modules.scraper_acoes.buscar_referencia_unitaria", return_value=referencia) as busca,
            patch("modules.scraper_acoes.hidratar_nomes_planilha"),
            patch("modules.scraper_acoes.precisa_buscar_nome", return_value=False),
            patch("modules.scraper_acoes.nome_empresa", return_value=""),
            patch("services.capital_yahoo.observar", return_value=None),
        ):
            yf.return_value.info = info
            updates, digest, _ = rodar_garimpo_acoes(
                planilha, agora, "30/12 19:20", None, tickers_lote=[ticker],
                sleep=lambda _: None,
            )
            if ticker == "RAIZ55":
                busca.assert_called_once_with(ticker, DIA)
            else:
                busca.assert_not_called()
        return {u["range"]: u["values"][0][0] for u in updates}, digest

    def test_raiz55_cotacao_unitaria_sem_multiplos_de_escala_incomprovada(self):
        celulas, digest = self.rodar(
            "RAIZ55", {"currentPrice": 11.35, "trailingEps": -1.08, "bookValue": 4.0}, REF
        )
        self.assertAlmostEqual(celulas["C2"], 0.1135)
        self.assertEqual(celulas["AG2"], "OK 30/12 19:20")
        for coluna in ("F2", "G2", "AC2", "AD2"):
            self.assertEqual(celulas[coluna], "")
        self.assertNotIn("RAIZ55", digest["falhas"])
        self.assertNotIn("11.35 ➔", str(digest))

    def test_sem_referencia_nao_carimba_nem_publica_cotacao_duvidosa(self):
        celulas, digest = self.rodar("RAIZ55", {"currentPrice": 11.35}, None)
        self.assertNotIn("C2", celulas)
        self.assertNotIn("AG2", celulas)
        self.assertIn("RAIZ55", digest["falhas"])

    def test_acao_padrao_preserva_preco_e_calculo_dos_multiplos(self):
        celulas, _ = self.rodar(
            "PETR4", {"currentPrice": 0, "regularMarketPrice": 40,
                      "trailingEps": 4, "bookValue": 20}, None,
        )
        self.assertEqual(celulas["C2"], 40)
        self.assertEqual(celulas["F2"], 10)
        self.assertEqual(celulas["G2"], 2)
        self.assertEqual(celulas["AC2"], 20)
        self.assertEqual(celulas["AD2"], 4)


class SnapshotUnidadeTeste(TestCase):
    def test_planilha_com_lote_antigo_so_gera_snapshot_canonico_do_dia(self):
        # Mesmo carimbo aparente do dia e preço positivo não comprovam
        # unidade. Nem uma linha especial já unitária é prova de pregão.
        linha = ["RAIZ55", "", "11,35"] + [""] * 30
        linha[5] = "-10,51"
        linha[32] = "OK 30/12 19:20"
        agora = datetime(2026, 12, 30, 20)
        payloads = montar_payloads_acoes(
            [["Ticker"], linha, ["PETR4", "", "39,50"]], agora)
        self.assertEqual([p["ticker"] for p in payloads], ["PETR4"])
        self.assertEqual(payloads[0]["preco"], 39.5)

        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conexao:
            conexao.execute(text("""
                CREATE TABLE mercado_cotacoes_eod (
                    ticker TEXT, classe TEXT, data_referencia DATE,
                    fechamento NUMERIC, fonte TEXT)
            """))
            conexao.execute(text("""
                INSERT INTO mercado_cotacoes_eod VALUES
                ('RAIZ55','ACAO','2026-12-29',0.1135,'BRAPI_LIST'),
                ('RAIZ55','ACAO','2026-12-30',11.35,'GOOGLE_SHEETS'),
                ('RAIZ55','FII','2026-12-30',13.90,'COTAHIST')
            """))
        factory = sessionmaker(bind=engine)
        universo = {"acoes": ["RAIZ55", "PETR4"], "fiis": []}
        with patch("services.empresas.universo_sistema", return_value=universo):
            with factory() as sessao:
                # Preço de ontem e fonte errada hoje não servem.
                self.assertEqual(_completar_orfaos(sessao, payloads, [], DIA, agora), (0, 0))
            with engine.begin() as conexao:
                conexao.execute(text("""
                    INSERT INTO mercado_cotacoes_eod VALUES
                    ('RAIZ55','ACAO','2026-12-30',0.112,'COTAHIST')
                """))
            with factory() as sessao:
                self.assertEqual(_completar_orfaos(sessao, payloads, [], DIA, agora), (1, 0))

        especial = next(p for p in payloads if p["ticker"] == "RAIZ55")
        self.assertAlmostEqual(especial["preco"], 0.112)
        self.assertEqual(especial["fonte"], FONTE_COTACAO_EOD)
        self.assertNotIn("pl", especial)
        engine.dispose()

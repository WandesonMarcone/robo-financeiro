"""Ação nova ganha fundamentos sem esperar a rodada trimestral.

Trava três comportamentos:
1. o universo da fila é a união planilha ∪ ativos(ACAO) — ticker que só
   existe no banco (Radar auto-add, catálogo CVM) entra na coleta;
2. enfileirar na entrada é idempotente — não duplica nem reprioriza quem
   já coletou com sucesso;
3. o modo "novos" seleciona só inéditos e falhas vencidas, e o dispatch
   automático usa o token do workflow quando não há token do Render.
"""
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from services.fila_fundamentos_acoes import (
    enfileirar_fundamentos,
    executar_fila,
    selecionar_pendentes,
    universo_fila,
)


def _engine():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker TEXT UNIQUE,"
            " cnpj TEXT, tipo TEXT)")
        conn.exec_driver_sql(
            "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
            " ('PETR4', NULL, 'ACAO'), ('NOVA3', NULL, 'ACAO'),"
            " ('MXRF11', NULL, 'FII')")
    return engine


class UniversoFilaTest(unittest.TestCase):
    def test_universo_e_uniao_planilha_e_ativos_acao(self):
        engine = _engine()
        with Session(engine) as sessao:
            universo = universo_fila(sessao, {"PETR4", "VALE3"})
        # VALE3 só na planilha, NOVA3 só no banco, MXRF11 é FII (fora).
        self.assertEqual(universo, {"PETR4", "VALE3", "NOVA3"})

    def test_executar_fila_coleta_ticker_que_so_existe_no_banco(self):
        engine = _engine()
        coletados = []

        def coletar(ticker, **kwargs):
            coletados.append(ticker)
            return {"status": "ok", "falhas": [], "metodos_prontos": 10,
                    "metodos_total": 10}

        class Aba:
            def col_values(self, _coluna):
                return ["TICKER", "PETR4"]

        class Planilha:
            def worksheet(self, _nome):
                return Aba()

        def fabrica():
            return Session(engine)

        identidade_fake = types.ModuleType("services.identidade_fundamentos_acoes")
        identidade_fake.IdentidadeFCA = lambda http_get=None: (lambda ticker: None)
        with patch("time.sleep", lambda *_: None), patch(
                "services.universo_acoes.sincronizar_universo",
                lambda *_: []), patch.dict(
                sys.modules,
                {"services.identidade_fundamentos_acoes": identidade_fake}):
            resultado = executar_fila(
                limite=10, session_factory=fabrica, planilha=Planilha(),
                coletar=coletar)
        self.assertIn("NOVA3", coletados)
        self.assertEqual(resultado["universo"], 2)


class EnfileirarTest(unittest.TestCase):
    def test_enfileira_inedito_uma_vez_so(self):
        engine = _engine()
        with Session(engine) as sessao:
            primeira = enfileirar_fundamentos(sessao, ["NOVA3"])
            sessao.commit()
            segunda = enfileirar_fundamentos(sessao, ["NOVA3"])
            sessao.commit()
            linhas = sessao.execute(text(
                "SELECT ticker, estado FROM fila_fundamentos_acoes")).all()
        self.assertEqual(primeira, ["NOVA3"])
        self.assertEqual(segunda, [])
        self.assertEqual(linhas, [("NOVA3", "PENDENTE")])

    def test_nao_reprioriza_quem_ja_coletou_ok(self):
        engine = _engine()
        with Session(engine) as sessao:
            enfileirar_fundamentos(sessao, ["PETR4"])
            sessao.execute(text(
                "UPDATE fila_fundamentos_acoes SET estado='OK',"
                " ultima_tentativa=CURRENT_TIMESTAMP,"
                " proxima_tentativa='2999-01-01' WHERE ticker='PETR4'"))
            sessao.commit()
            de_novo = enfileirar_fundamentos(sessao, ["PETR4"])
            sessao.commit()
            estado = sessao.execute(text(
                "SELECT estado FROM fila_fundamentos_acoes"
                " WHERE ticker='PETR4'")).scalar()
        self.assertEqual(de_novo, [])
        self.assertEqual(estado, "OK")


class ModoNovosTest(unittest.TestCase):
    def test_somente_novos_e_falhas_vencidas(self):
        agora = datetime(2026, 12, 11, tzinfo=timezone.utc)
        estados = {
            "VELH3": {"estado": "OK",
                      "ultima_tentativa": agora - timedelta(days=30),
                      "proxima_tentativa": agora - timedelta(days=1)},
            "RUIM3": {"estado": "FALHA",
                      "ultima_tentativa": agora - timedelta(hours=7),
                      "proxima_tentativa": agora - timedelta(hours=1)},
            "PARC3": {"estado": "PARCIAL",
                      "ultima_tentativa": agora - timedelta(days=3),
                      "proxima_tentativa": agora - timedelta(days=1)},
        }
        selecionados = selecionar_pendentes(
            ["VELH3", "RUIM3", "PARC3", "NOVA3"], estados, agora, 10,
            somente_novos_e_falhas=True)
        self.assertEqual(selecionados, ["NOVA3", "RUIM3"])


class RadarEnfileiraTest(unittest.TestCase):
    def test_acao_nova_do_radar_entra_na_fila_fii_nao(self):
        from datetime import date
        from decimal import Decimal

        from services.radar_adicionar_ativos import adicionar_ativos_aprovados

        engine = _engine()
        eventos = [
            {"ticker": "BOA3", "classe": "ACAO", "referencia": date(2026, 12, 11),
             "preco_atual": Decimal("10"), "variacao": Decimal("-5"),
             "direcao": "queda", "periodo": "diario"},
            {"ticker": "NOVO11", "classe": "FII", "referencia": date(2026, 12, 11),
             "preco_atual": Decimal("10"), "variacao": Decimal("-5"),
             "direcao": "queda", "periodo": "diario"},
        ]
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, eventos, date(2026, 12, 11))
            fila = sessao.execute(text(
                "SELECT ticker FROM fila_fundamentos_acoes")).scalars().all()
        self.assertEqual(len(resultado["adicionados"]), 2)
        self.assertEqual(fila, ["BOA3"])


class DispatchNovosTest(unittest.TestCase):
    @patch("services.github_actions.requests.post")
    def test_dispara_modo_novos_com_token_do_workflow(self, post):
        from services.github_actions import disparar_fundamentos_novos

        post.return_value = Mock(status_code=204, text="")
        ambiente = {"GITHUB_TOKEN": "token-do-workflow",
                    "GITHUB_REPOSITORY": "dono/repo"}
        with patch.dict(os.environ, ambiente, clear=False):
            os.environ.pop("GITHUB_ACTIONS_TOKEN", None)
            ok, _mensagem = disparar_fundamentos_novos()
        self.assertTrue(ok)
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["json"]["inputs"], {"modo": "novos"})
        self.assertTrue(
            post.call_args.args[0].endswith("/fundamentos-valuation.yml/dispatches"))

    @patch("services.github_actions.requests.post")
    def test_nao_dispara_de_dentro_do_proprio_workflow(self, post):
        from services.github_actions import disparar_fundamentos_novos

        ambiente = {"GITHUB_ACTIONS_TOKEN": "segredo",
                    "GITHUB_WORKFLOW": "Fundamentos para valuation"}
        with patch.dict(os.environ, ambiente, clear=False):
            ok, _mensagem = disparar_fundamentos_novos()
        self.assertFalse(ok)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()

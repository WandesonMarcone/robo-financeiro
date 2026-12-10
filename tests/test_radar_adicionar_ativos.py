import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from services.configuracoes_alertas import normalizar_configuracao
from services.mercado_amplo import calcular_ranking
from services.radar_adicionar_ativos import (
    LIMITE_ADICOES_POR_RUN,
    adicionar_ativos_aprovados,
)


def _engine_com_ativos():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker TEXT UNIQUE,"
            " cnpj TEXT, tipo TEXT)")
    return engine


def _engine_com_cadastro():
    engine = _engine_com_ativos()
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE cadastro_cnpj_acoes (ticker TEXT PRIMARY KEY,"
            " cnpj TEXT NOT NULL)")
        conn.exec_driver_sql(
            "CREATE TABLE cadastro_cnpj_fiis (ticker TEXT PRIMARY KEY,"
            " cnpj TEXT NOT NULL)")
        conn.exec_driver_sql(
            "INSERT INTO cadastro_cnpj_acoes (ticker, cnpj) VALUES"
            " ('NOVA3', '33000167000101')")
        conn.exec_driver_sql(
            "INSERT INTO cadastro_cnpj_fiis (ticker, cnpj) VALUES"
            " ('NOVO11', '16706958000132')")
    return engine


def _evento(ticker, classe="ACAO"):
    return {"ticker": ticker, "classe": classe, "referencia": date(2026, 12, 7),
            "preco_atual": Decimal("10"), "variacao": Decimal("-5"),
            "direcao": "queda", "periodo": "diario"}


class SessaoComFalhaNoSegundoInsert:
    """Envolve uma Session real e levanta no 2º INSERT em ativos."""

    def __init__(self, sessao):
        self._sessao = sessao
        self.inserts = 0

    def execute(self, stmt, params=None):
        if "INSERT INTO ativos" in str(stmt):
            self.inserts += 1
            if self.inserts == 2:
                raise RuntimeError("insert falhou (simulado)")
        return self._sessao.execute(stmt, params or {})

    def rollback(self):
        return self._sessao.rollback()

    def commit(self):
        return self._sessao.commit()


class RadarAdicionarAtivosTest(unittest.TestCase):
    def test_aprovado_novo_e_inserido_com_cnpj_null_e_tipo_correto(self):
        engine = _engine_com_ativos()
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, [_evento("NOVA3", "ACAO"), _evento("NOVO11", "FII")],
                date(2026, 12, 7))
            linhas = sessao.execute(
                text("SELECT ticker, cnpj, tipo FROM ativos ORDER BY ticker")).all()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"},
                          {"ticker": "NOVO11", "classe": "FII"}])
        self.assertEqual(resultado["ja_acompanhados"], [])
        self.assertEqual(resultado["adiados_por_limite"], [])
        self.assertEqual(resultado["falhas"], [])
        self.assertEqual([(t, c, tipo) for t, c, tipo in linhas],
                         [("NOVA3", None, "ACAO"), ("NOVO11", None, "FII")])

    def test_ticker_ja_acompanhado_nao_e_duplicado(self):
        engine = _engine_com_ativos()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo)"
                " VALUES ('VELH3', NULL, 'ACAO')")
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, [_evento("VELH3", "ACAO"), _evento("NOVA3", "ACAO")],
                date(2026, 12, 7))
            total = sessao.execute(
                text("SELECT COUNT(*) FROM ativos")).scalar()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"}])
        self.assertEqual(resultado["ja_acompanhados"],
                         [{"ticker": "VELH3", "classe": "ACAO"}])
        self.assertEqual(total, 2)

    def test_teto_de_dez_por_run_adia_o_restante(self):
        self.assertEqual(LIMITE_ADICOES_POR_RUN, 10)
        engine = _engine_com_ativos()
        eventos = [_evento(f"NOVO{n:02d}", "ACAO") for n in range(12)]
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(sessao, eventos,
                                                   date(2026, 12, 7))
            total = sessao.execute(
                text("SELECT COUNT(*) FROM ativos")).scalar()
        self.assertEqual(len(resultado["adicionados"]), 10)
        self.assertEqual([t["ticker"] for t in resultado["adiados_por_limite"]],
                         ["NOVO10", "NOVO11"])
        self.assertEqual(total, 10)

    def test_falha_num_ativo_nao_impede_os_demais_nem_levanta(self):
        engine = _engine_com_ativos()
        eventos = [_evento("BOA3", "ACAO"), _evento("RUIM3", "ACAO"),
                   _evento("OUTR3", "ACAO")]
        with Session(engine) as sessao:
            embrulhada = SessaoComFalhaNoSegundoInsert(sessao)
            resultado = adicionar_ativos_aprovados(embrulhada, eventos,
                                                   date(2026, 12, 7))
            linhas = sessao.execute(
                text("SELECT ticker FROM ativos ORDER BY ticker")).scalars().all()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "BOA3", "classe": "ACAO"},
                          {"ticker": "OUTR3", "classe": "ACAO"}])
        self.assertEqual(len(resultado["falhas"]), 1)
        self.assertEqual(resultado["falhas"][0]["ticker"], "RUIM3")
        self.assertIn("simulado", resultado["falhas"][0]["erro"])
        self.assertEqual(linhas, ["BOA3", "OUTR3"])

    def test_evento_etf_bdr_e_ignorado(self):
        engine = _engine_com_ativos()
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, [_evento("IVVB11", "ETF"), _evento("AAPL34", "BDR"),
                         _evento("NOVA3", "ACAO")],
                date(2026, 12, 7))
            total = sessao.execute(
                text("SELECT COUNT(*) FROM ativos")).scalar()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"}])
        self.assertEqual(resultado["ignorados"],
                         [{"ticker": "IVVB11", "classe": "ETF"},
                          {"ticker": "AAPL34", "classe": "BDR"}])
        self.assertEqual(total, 1)

    def test_sem_qualificados_nao_faz_nada(self):
        engine = _engine_com_ativos()
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(sessao, [], date(2026, 12, 7))
        self.assertEqual(resultado, {"adicionados": [], "ja_acompanhados": [],
                                     "adiados_por_limite": [], "ignorados": [],
                                     "falhas": []})

    def test_resumo_vai_para_github_step_summary_quando_existe(self):
        engine = _engine_com_ativos()
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".md") as tmp:
            caminho = tmp.name
        try:
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": caminho}):
                with Session(engine) as sessao:
                    adicionar_ativos_aprovados(
                        sessao, [_evento("NOVA3", "ACAO")], date(2026, 12, 7))
            with open(caminho, encoding="utf-8") as arquivo:
                conteudo = arquivo.read()
            self.assertIn("Radar — ativos adicionados ao universo", conteudo)
            self.assertIn("NOVA3", conteudo)
            self.assertIn("2026-12-07", conteudo)
        finally:
            os.unlink(caminho)


    def test_aprovado_com_cnpj_no_cadastro_e_inserido_com_cnpj(self):
        engine = _engine_com_cadastro()
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, [_evento("NOVA3", "ACAO"), _evento("NOVO11", "FII")],
                date(2026, 12, 7))
            linhas = sessao.execute(
                text("SELECT ticker, cnpj, tipo FROM ativos ORDER BY ticker")).all()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"},
                          {"ticker": "NOVO11", "classe": "FII"}])
        self.assertEqual([(t, c, tipo) for t, c, tipo in linhas],
                         [("NOVA3", "33000167000101", "ACAO"),
                          ("NOVO11", "16706958000132", "FII")])

    def test_cnpj_ja_usado_por_outro_ticker_entra_com_cnpj_repetido(self):
        # Modelo por empresa (migração 0039): o CNPJ é único por EMPRESA,
        # não por ticker. NOVA3 é outra classe da mesma emissora de VELH3:
        # entra COM o CNPJ (repetido) e é vinculada à mesma empresa — a
        # regra antiga ("um ticker por CNPJ", que deixava o segundo com
        # NULL) foi revertida.
        engine = _engine_com_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE empresas (id INTEGER PRIMARY KEY,"
                " cnpj TEXT UNIQUE, nome TEXT NOT NULL, raiz TEXT,"
                " fonte TEXT, situacao TEXT, evidencia TEXT,"
                " criado_em TIMESTAMP, atualizado_em TIMESTAMP)")
            conn.exec_driver_sql(
                "CREATE TABLE empresa_ativos (id INTEGER PRIMARY KEY,"
                " empresa_id INTEGER NOT NULL, ativo_id INTEGER NOT NULL,"
                " fonte TEXT, evidencia TEXT, criado_em TIMESTAMP,"
                " UNIQUE(empresa_id, ativo_id), UNIQUE(ativo_id))")
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo)"
                " VALUES ('VELH3', '33000167000101', 'ACAO')")
            # VELH3 já está vinculada à empresa dela (como acontece quando
            # um ticker entra pelo fluxo normal).
            conn.exec_driver_sql(
                "INSERT INTO empresas (id, cnpj, nome, raiz, fonte,"
                " situacao) VALUES (1, '33000167000101', 'VELHA SA',"
                " 'VELH', 'TESTE', 'confirmada')")
            conn.exec_driver_sql(
                "INSERT INTO empresa_ativos (empresa_id, ativo_id, fonte)"
                " VALUES (1, 1, 'TESTE')")
        with Session(engine) as sessao:
            resultado = adicionar_ativos_aprovados(
                sessao, [_evento("NOVA3", "ACAO")], date(2026, 12, 7))
            cnpj = sessao.execute(
                text("SELECT cnpj FROM ativos WHERE ticker='NOVA3'")).scalar()
            empresa_velh = sessao.execute(
                text("SELECT empresa_id FROM empresa_ativos ea"
                     " JOIN ativos a ON a.id=ea.ativo_id"
                     " WHERE a.ticker='VELH3'")).scalar()
            empresa_nova = sessao.execute(
                text("SELECT empresa_id FROM empresa_ativos ea"
                     " JOIN ativos a ON a.id=ea.ativo_id"
                     " WHERE a.ticker='NOVA3'")).scalar()
        self.assertEqual(resultado["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"}])
        self.assertEqual(cnpj, "33000167000101")
        self.assertIsNotNone(empresa_nova)
        self.assertEqual(empresa_nova, empresa_velh)


class CalcularRankingDescritivosTest(unittest.TestCase):
    def test_calcular_ranking_inclui_descritivos_no_evento(self):
        """As 4 chaves da lista Brapi chegam ao evento (mesmo formato de
        buscar_lote); quando a cotação não as traz, ficam None."""
        ref = date(2026, 12, 4)
        config = normalizar_configuracao({})
        atual = [dict(ticker="ACAO3", classe="ACAO", preco=Decimal("90"),
                      variacao_dia=Decimal("-10"), data=ref,
                      volume=Decimal("200000"), nome="Acao Tres SA",
                      setor="Financeiro", subsetor="Bancos",
                      valor_mercado=Decimal("123456789")),
                 dict(ticker="OUTR3", classe="ACAO", preco=Decimal("95"),
                      variacao_dia=Decimal("-5"), data=ref,
                      volume=Decimal("200000"))]
        eventos = calcular_ranking(atual, [], config, "diario", ref,
                                   negocios_minimos=0)
        por_ticker = {e["ticker"]: e for e in eventos}
        self.assertEqual(por_ticker["ACAO3"]["nome"], "Acao Tres SA")
        self.assertEqual(por_ticker["ACAO3"]["setor"], "Financeiro")
        self.assertEqual(por_ticker["ACAO3"]["subsetor"], "Bancos")
        self.assertEqual(por_ticker["ACAO3"]["valor_mercado"],
                         Decimal("123456789"))
        self.assertIsNone(por_ticker["OUTR3"]["nome"])
        self.assertIsNone(por_ticker["OUTR3"]["setor"])
        self.assertIsNone(por_ticker["OUTR3"]["subsetor"])
        self.assertIsNone(por_ticker["OUTR3"]["valor_mercado"])


class ExecutarRankingAdicionarTest(unittest.TestCase):
    """Integração do hook em scripts/mercado_amplo_eod.py::executar_ranking."""

    def setUp(self):
        self.ref = date(2026, 12, 7)
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cargas_eod (data_referencia DATE PRIMARY KEY,"
                " fonte TEXT, instrumentos INTEGER, cotacoes INTEGER)")
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, classe TEXT,"
                " ticker TEXT, fechamento NUMERIC, variacao_dia NUMERIC,"
                " volume_financeiro_estimado NUMERIC, fonte TEXT,"
                " PRIMARY KEY(data_referencia,classe,ticker))")
            conn.exec_driver_sql(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker TEXT UNIQUE,"
                " cnpj TEXT, tipo TEXT)")
            conn.exec_driver_sql(
                "INSERT INTO mercado_cargas_eod VALUES ('2026-12-07','BRAPI_LIST',2,2)")
            conn.exec_driver_sql(
                "INSERT INTO mercado_cotacoes_eod VALUES"
                " ('2026-12-07','ACAO','NOVA3',90,-10,200000,'BRAPI_LIST'),"
                " ('2026-12-07','FII','NOVO11',97,-3,200000,'BRAPI_LIST')")
        self.config = {"global": {"min_volume": 100000, "min_price": 1,
                                  "admin_all_market": True}}
        self.aprovados = [_evento("NOVA3", "ACAO"), _evento("NOVO11", "FII")]

    def _executar(self, sessao, periodo="diario", **mocks):
        from scripts.mercado_amplo_eod import executar_ranking
        patches = [
            patch("scripts.mercado_amplo_eod.obter_configuracao_alertas",
                  return_value=self.config),
            patch("scripts.mercado_amplo_eod.calcular_ranking",
                  return_value=self.aprovados),
            patch("scripts.mercado_amplo_eod.registrar_eventos"),
            patch("scripts.mercado_amplo_eod.filtrar_por_oportunidade",
                  return_value=(self.aprovados,
                                {"aprovados": 2, "reprovados": 0, "sem_dados": 0})),
            patch("scripts.mercado_amplo_eod.entregar_movimentos_amplos",
                  return_value=2),
        ]
        for nome, alvo in mocks.items():
            patches.append(patch(
                f"scripts.mercado_amplo_eod.{nome}", alvo))
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])
        return executar_ranking(sessao, periodo, self.ref,
                                enviar=Mock(), destino="123")

    def test_diario_adiciona_aprovados_e_retorna_adicionados(self):
        with Session(self.engine) as sessao:
            resultado = self._executar(sessao)
            linhas = sessao.execute(
                text("SELECT ticker, tipo FROM ativos ORDER BY ticker")).all()
        self.assertEqual(resultado["enviados"], 2)
        self.assertEqual(resultado["adicionados"]["adicionados"],
                         [{"ticker": "NOVA3", "classe": "ACAO"},
                          {"ticker": "NOVO11", "classe": "FII"}])
        self.assertEqual([(t, tipo) for t, tipo in linhas],
                         [("NOVA3", "ACAO"), ("NOVO11", "FII")])

    def test_semanal_nao_adiciona(self):
        with Session(self.engine) as sessao:
            resultado = self._executar(sessao, periodo="semanal")
            total = sessao.execute(
                text("SELECT COUNT(*) FROM ativos")).scalar()
        self.assertEqual(resultado["enviados"], 2)
        self.assertEqual(resultado["adicionados"]["adicionados"], [])
        self.assertEqual(total, 0)

    def test_adicao_falha_nao_quebra_ranking_nem_envio(self):
        with Session(self.engine) as sessao:
            resultado = self._executar(
                sessao,
                adicionar_ativos_aprovados=Mock(
                    side_effect=RuntimeError("neon fora do ar")))
            total = sessao.execute(
                text("SELECT COUNT(*) FROM ativos")).scalar()
        self.assertEqual(resultado["enviados"], 2)
        self.assertEqual(resultado["eventos"], 2)
        self.assertEqual(resultado["adicionados"]["adicionados"], [])
        self.assertEqual(total, 0)


if __name__ == "__main__":
    unittest.main()


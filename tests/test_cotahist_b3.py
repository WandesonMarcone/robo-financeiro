import io
import unittest
import zipfile
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from scripts.mercado_amplo_eod import importar_cotahist, simular_ranking_cotahist
from services.cotahist_b3 import ler_cotahist


def linha(ticker, codbdi="02", tpmerc="010", especi="ON", preult=1000,
          totneg=100, quat=10000, vol=10000000, fatcot=1, data="20261216",
          nomres="EMPRESA"):
    """Registro 01 de 245 bytes no layout oficial (posições 1-based)."""
    campos = [" "] * 245

    def por(inicio, texto):
        for i, c in enumerate(str(texto)):
            campos[inicio - 1 + i] = c

    por(1, "01")
    por(3, data)
    por(11, codbdi)
    por(13, ticker.ljust(12))
    por(25, tpmerc)
    por(28, nomres.ljust(12))
    por(40, especi.ljust(10))
    por(53, "R$  ")
    for inicio in (57, 70, 83, 96, 109, 122, 135):
        por(inicio, f"{preult:013d}")
    por(148, f"{totneg:05d}")
    por(153, f"{quat:018d}")
    por(171, f"{vol:018d}")
    por(189, f"{0:013d}")
    por(202, "0")
    por(203, "99991231")
    por(211, f"{fatcot:07d}")
    por(218, f"{0:013d}")
    por(231, "BRTESTACNOR0")
    por(243, "001")
    resultado = "".join(campos)
    assert len(resultado) == 245
    return resultado


def arquivo(linhas, data="20261216"):
    header = ("00COTAHIST.2026BOVESPA " + data).ljust(245)
    trailer = ("99COTAHIST.2026BOVESPA " + data
               + f"{len(linhas) + 2:011d}").ljust(245)
    return ("\r\n".join([header, *linhas, trailer]) + "\r\n").encode("latin-1")


class CotahistParserTest(unittest.TestCase):
    def setUp(self):
        self.ref = date(2026, 12, 16)

    def test_parse_basico_e_zip(self):
        conteudo = arquivo([
            linha("PETR4", preult=3891, totneg=81379, vol=348451240900),
            linha("MXRF11", codbdi="12", especi="CI", preult=839),
            linha("NVDC34", codbdi="34", especi="DRN", preult=1483),
        ])
        ativos, cotacoes, _ = ler_cotahist(conteudo, self.ref)
        self.assertEqual(ativos, {("ACAO", "PETR4"), ("FII", "MXRF11"),
                                  ("BDR", "NVDC34")})
        petr = cotacoes[0]
        self.assertEqual(petr["preco"], Decimal("38.91"))
        self.assertEqual(petr["volume"], Decimal("3484512409.00"))
        self.assertEqual(petr["negocios"], 81379)
        # ZIP diário é aceito do mesmo jeito.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as pacote:
            pacote.writestr("COTAHIST_D16122026.TXT", conteudo)
        self.assertEqual(ler_cotahist(buffer.getvalue(), self.ref)[0], ativos)

    def test_fatcot_preco_por_unidade_raiz55(self):
        # RAIZ55 real 16/12: lote de 100 a R$ 13,90 -> R$ 0,139/unidade,
        # mesma escala da carga brapi (R$ 0,144 em 15/12). Gravar 13,90
        # geraria variação falsa de ~100x no ranking.
        _, cotacoes, _ = ler_cotahist(
            arquivo([linha("RAIZ55", especi="PNA P   N2", preult=1390,
                           fatcot=100, vol=165402259)]), self.ref)
        self.assertEqual(cotacoes[0]["preco"], Decimal("0.139"))
        self.assertEqual(cotacoes[0]["fatcot"], 100)
        self.assertEqual(cotacoes[0]["volume"], Decimal("1654022.59"))

    def test_classe_cadastro_primeiro_e_sem_chute(self):
        conteudo = arquivo([
            linha("BOVA11", codbdi="14", especi="CI", preult=16105),
            linha("PREE11", codbdi="14", especi="CI", preult=1000),
            linha("NOVO34", codbdi="34", especi="DRN", preult=1000),
            linha("GFSA12", codbdi="22", especi="BNS ORD", preult=100),
            linha("IBOV11", codbdi="02", especi="IBO/", preult=16340100,
                  fatcot=100),
            linha("PETRA123", codbdi="78", tpmerc="070", especi="PN",
                  preult=100),
        ])
        ativos, _, ignorados = ler_cotahist(
            conteudo, self.ref, cadastro={"BOVA11": "ETF"})
        # ETF só entra pelo cadastro; CODBDI 14 sem cadastro não é chutado.
        self.assertEqual(ativos, {("ETF", "BOVA11"), ("BDR", "NOVO34")})
        self.assertEqual(ignorados["codbdi_14_sem_cadastro"], 1)
        self.assertEqual(ignorados["indice"], 1)
        self.assertEqual(ignorados["fora_do_mercado_a_vista"], 1)

    def test_falha_fechado(self):
        boa = linha("PETR4")
        with self.assertRaisesRegex(ValueError, "pregão do COTAHIST"):
            ler_cotahist(arquivo([linha("PETR4", data="20261215")]), self.ref)
        with self.assertRaisesRegex(ValueError, "duplicado"):
            ler_cotahist(arquivo([boa, boa]), self.ref)
        truncado = arquivo([boa]).replace(b"00000000003", b"00000000009")
        with self.assertRaisesRegex(ValueError, "truncado"):
            ler_cotahist(truncado, self.ref)
        with self.assertRaisesRegex(ValueError, "245"):
            ler_cotahist(arquivo([boa])[:-10], self.ref)


class CotahistImportacaoTest(unittest.TestCase):
    def setUp(self):
        self.ref = date(2026, 12, 16)
        self.minimos = {"ACAO": 1, "FII": 1, "ETF": 1, "BDR": 1}
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE mercado_universo_eod (data_referencia DATE, "
                "classe TEXT, ticker TEXT, fonte TEXT, "
                "PRIMARY KEY(data_referencia,classe,ticker))")
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cotacoes_eod (data_referencia DATE, "
                "classe TEXT, ticker TEXT, fechamento NUMERIC, "
                "variacao_dia NUMERIC, volume_financeiro_estimado NUMERIC, "
                "fonte TEXT, PRIMARY KEY(data_referencia,classe,ticker))")
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cargas_eod (data_referencia DATE "
                "PRIMARY KEY, fonte TEXT, instrumentos INTEGER, "
                "cotacoes INTEGER)")
            conn.exec_driver_sql(
                "CREATE TABLE configuracoes_sistema (chave TEXT PRIMARY KEY, "
                "valor TEXT, descricao TEXT, atualizado_em TIMESTAMP)")
            # Carga anterior (15/12, brapi): cadastro + base da variação.
            for classe, ticker, preco in (
                    ("ACAO", "PETR4", 40), ("FII", "MXRF11", 10),
                    ("ETF", "BOVA11", 160), ("BDR", "NVDC34", 10)):
                conn.execute(text(
                    "INSERT INTO mercado_universo_eod VALUES "
                    "('2026-12-15',:c,:t,'BRAPI_LIST')"),
                    {"c": classe, "t": ticker})
                conn.execute(text(
                    "INSERT INTO mercado_cotacoes_eod VALUES "
                    "('2026-12-15',:c,:t,:p,0,1000000,'BRAPI_LIST')"),
                    {"c": classe, "t": ticker, "p": preco})
            conn.execute(text(
                "INSERT INTO mercado_cargas_eod VALUES "
                "('2026-12-15','BRAPI_LIST',4,4)"))
        self.sessao = Session(engine)
        self.conteudo = arquivo([
            linha("PETR4", preult=4400, vol=100000000),          # +10%
            linha("MXRF11", codbdi="12", especi="CI", preult=1000),
            linha("BOVA11", codbdi="14", especi="CI", preult=16000),
            linha("NVDC34", codbdi="34", especi="DRN", preult=1000),
        ])

    def tearDown(self):
        self.sessao.close()

    def test_importa_rotulado_idempotente_e_variacao(self):
        for _ in range(2):
            resultado = importar_cotahist(
                self.sessao, self.conteudo, self.ref, self.minimos)
        self.assertEqual(resultado["fonte"], "COTAHIST")
        self.assertEqual(resultado["cotacoes"], 4)
        linhas = self.sessao.execute(text(
            "SELECT ticker, fechamento, variacao_dia, fonte FROM "
            "mercado_cotacoes_eod WHERE data_referencia='2026-12-16' "
            "ORDER BY ticker")).all()
        self.assertEqual(len(linhas), 4)
        petr = [l for l in linhas if l[0] == "PETR4"][0]
        self.assertEqual(Decimal(str(petr[1])), Decimal("44"))
        self.assertEqual(Decimal(str(petr[2])), Decimal("10"))
        self.assertEqual(petr[3], "COTAHIST")

    def test_nao_sobrescreve_outra_fonte_sem_substituir(self):
        importar_cotahist(self.sessao, self.conteudo, self.ref, self.minimos)
        self.sessao.execute(text(
            "UPDATE mercado_cargas_eod SET fonte='BRAPI_LIST' "
            "WHERE data_referencia='2026-12-16'"))
        self.sessao.commit()
        with self.assertRaisesRegex(RuntimeError, "não sobrescreve"):
            importar_cotahist(self.sessao, self.conteudo, self.ref,
                              self.minimos)
        resultado = importar_cotahist(
            self.sessao, self.conteudo, self.ref, self.minimos,
            substituir=True)
        self.assertEqual(resultado["fonte"], "COTAHIST")

    def test_dry_run_simula_ranking_sem_gravar(self):
        resultado = simular_ranking_cotahist(
            self.sessao, self.conteudo, self.ref, self.minimos)
        self.assertEqual(resultado["eventos"], 1)
        self.assertEqual(resultado["ranking"][0]["ticker"], "PETR4")
        cargas = self.sessao.execute(text(
            "SELECT count(*) FROM mercado_cargas_eod "
            "WHERE data_referencia='2026-12-16'")).scalar()
        self.assertEqual(cargas, 0)


if __name__ == "__main__":
    unittest.main()

"""Regressões da coleta de informes mensais de FIIs (lote 12/12).

Causa: `dados_financeiros_fiis` parou em 01/09/2026 com 18/35 FIIs,
`data_coleta` NULL nas 155 linhas e vacância zerada. O diagnóstico
cravou, com o arquivo da CVM baixado ao vivo em 11/12:
- a fonte está completa e atual (inf_mensal_fii_2026.zip, atualizado
  05/12: os 35 CNPJs do cadastro, jan–out/2026, nos 3 CSVs) — o
  problema é o coletor e o agendamento, não a fonte;
- o coletor nunca preenchia `data_coleta`/`fonte`/`url_origem`
  (as colunas existem na tabela, mas o modelo nem as mapeava) e não
  lia `Valor_Patrimonial_Cotas` nem `Percentual_Dividend_Yield_Mes`,
  que o complemento do informe mensal traz;
- a única agenda era o APScheduler interno do Render (dia 12), sem
  registro de evento — a rodada de 12/11 não aconteceu e ninguém
  percebeu (a coleta passou a ter workflow mensal no GitHub);
- vacância NÃO existe no informe mensal (nenhuma coluna nos 3 CSVs)
  — ela só existe nos relatórios gerenciais, então continua fora
  deste coletor por desenho, não por bug.
"""

import csv
import io
import unittest
import zipfile
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import pipeline_dados.modelos_catalogo  # registra a tabela empresas no Base
from pipeline_dados.banco_dados import (
    Ativo,
    Base,
    DadosFinanceirosFiis,
    TipoAtivo,
)
from pipeline_dados.coletor_fiis import (
    URL_INFORME_MENSAL,
    processar_informes_fiis_cvm,
)

CNPJ_GGRC11 = "26.614.291/0001-00"
CNPJ_ALZR11 = "28.737.771/0001-85"
CNPJ_DESCONHECIDO = "00.000.000/0001-91"


def _zip_informes():
    """ZIP com os 3 CSVs do informe mensal, no formato real da CVM."""
    geral = io.StringIO()
    escritor = csv.writer(geral, delimiter=";")
    escritor.writerow(["CNPJ_Fundo_Classe", "Data_Referencia", "Versao", "Nome_Fundo_Classe"])
    escritor.writerow([CNPJ_GGRC11, "2026-09-01", "1", "GGR COVEPI RENDA FUNDO DE INVESTIMENTO IMOBILIARIO"])
    escritor.writerow([CNPJ_GGRC11, "2026-10-01", "1", "GGR COVEPI RENDA FUNDO DE INVESTIMENTO IMOBILIARIO"])
    escritor.writerow([CNPJ_ALZR11, "2026-10-01", "1", "ALIANZA TRUST RENDA IMOBILIARIA FUNDO DE INVESTIMENTO IMOBILIARIO"])
    escritor.writerow([CNPJ_DESCONHECIDO, "2026-10-01", "1", "FUNDO DESCONHECIDO"])
    complemento = io.StringIO()
    escritor = csv.writer(complemento, delimiter=";")
    escritor.writerow([
        "CNPJ_Fundo_Classe", "Data_Referencia", "Versao",
        "Total_Numero_Cotistas", "Valor_Ativo", "Patrimonio_Liquido",
        "Cotas_Emitidas", "Valor_Patrimonial_Cotas",
        "Percentual_Dividend_Yield_Mes",
    ])
    escritor.writerow([CNPJ_GGRC11, "2026-09-01", "1", "1000", "1000000.00", "900000.00", "100000", "9.00", "0.008"])
    escritor.writerow([CNPJ_GGRC11, "2026-10-01", "1", "1010", "1010000.00", "910000.00", "100000", "9.10", "0.009"])
    escritor.writerow([CNPJ_ALZR11, "2026-10-01", "1", "5000", "2000000.00", "1900000.00", "200000", "9.50", "0.007"])
    escritor.writerow([CNPJ_DESCONHECIDO, "2026-10-01", "1", "10", "1000.00", "900.00", "100", "9.00", "0.008"])
    ativo_passivo = io.StringIO()
    escritor = csv.writer(ativo_passivo, delimiter=";")
    escritor.writerow(["CNPJ_Fundo_Classe", "Data_Referencia", "Versao", "Disponibilidades"])
    escritor.writerow([CNPJ_GGRC11, "2026-09-01", "1", "50000.00"])
    escritor.writerow([CNPJ_GGRC11, "2026-10-01", "1", "51000.00"])
    escritor.writerow([CNPJ_ALZR11, "2026-10-01", "1", "80000.00"])
    escritor.writerow([CNPJ_DESCONHECIDO, "2026-10-01", "1", "100.00"])
    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        pacote.writestr("inf_mensal_fii_geral_2026.csv", geral.getvalue().encode("latin1"))
        pacote.writestr("inf_mensal_fii_complemento_2026.csv", complemento.getvalue().encode("latin1"))
        pacote.writestr("inf_mensal_fii_ativo_passivo_2026.csv", ativo_passivo.getvalue().encode("latin1"))
    return conteudo.getvalue()


def _sessao_com_fiis():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add(Ativo(ticker="GGRC11", cnpj=CNPJ_GGRC11, tipo=TipoAtivo.FII))
    sessao.add(Ativo(ticker="ALZR11", cnpj=CNPJ_ALZR11, tipo=TipoAtivo.FII))
    sessao.commit()
    return engine, sessao


def _coletar(sessao, conteudo):
    resposta = SimpleNamespace(status_code=200, content=conteudo)
    return processar_informes_fiis_cvm(
        ano=2026,
        session=sessao,
        http_get=lambda *_args, **_kwargs: resposta,
    )


class TesteColetorFiis(unittest.TestCase):
    def test_coleta_grava_metricas_e_proveniencia(self):
        engine, sessao = _sessao_com_fiis()
        try:
            resultado = _coletar(sessao, _zip_informes())

            self.assertEqual(resultado.status, "gravado")
            self.assertEqual(resultado.gravados, 3)
            self.assertEqual(resultado.sem_ativo, 1)
            linhas = (
                sessao.query(DadosFinanceirosFiis)
                .order_by(DadosFinanceirosFiis.ativo_id, DadosFinanceirosFiis.data_referencia)
                .all()
            )
            self.assertEqual(len(linhas), 3)
            ggrc_set = [l for l in linhas if l.data_referencia.isoformat() == "2026-09-01"][0]
            self.assertAlmostEqual(ggrc_set.patrimonio_liquido, 900000.00)
            self.assertEqual(ggrc_set.cotistas, 1000)
            self.assertAlmostEqual(ggrc_set.ativo_total, 1000000.00)
            self.assertAlmostEqual(ggrc_set.disponibilidades_caixa, 50000.00)
            self.assertAlmostEqual(ggrc_set.cotas_emitidas, 100000)
            self.assertAlmostEqual(ggrc_set.valor_patrimonial_cotas, 9.00)
            self.assertAlmostEqual(ggrc_set.percentual_dividend_yield_mes, 0.008)
            # Proveniência: antes era NULL em 100% das linhas.
            self.assertIsNotNone(ggrc_set.data_coleta)
            self.assertEqual(ggrc_set.fonte, "CVM — Informe Mensal")
            self.assertEqual(ggrc_set.url_origem, URL_INFORME_MENSAL.format(ano=2026))
        finally:
            sessao.close()
            engine.dispose()

    def test_recoleta_e_idempotente_e_atualiza_proveniencia(self):
        engine, sessao = _sessao_com_fiis()
        try:
            _coletar(sessao, _zip_informes())
            resultado = _coletar(sessao, _zip_informes())

            linhas = sessao.query(DadosFinanceirosFiis).all()
            self.assertEqual(len(linhas), 3)
            self.assertTrue(all(l.data_coleta is not None for l in linhas))
            self.assertEqual(resultado.status, "gravado")
        finally:
            sessao.close()
            engine.dispose()

    def test_fundo_sem_cadastro_e_contado_como_sem_ativo(self):
        engine, sessao = _sessao_com_fiis()
        try:
            resultado = _coletar(sessao, _zip_informes())

            self.assertEqual(resultado.sem_ativo, 1)
            tickers = {a.ticker for a in sessao.query(Ativo).all()}
            self.assertNotIn("DESCONHECIDO", tickers)
        finally:
            sessao.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()

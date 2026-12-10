"""Modelo por empresa (migração 0039): vínculo ticker <-> empresa.

Cobre o mecanismo automático (find-or-create por CNPJ, com o fallback
provisório pela raiz de 4 letras) e o fluxo de captura do CNPJ:
Plano A — cadastro, depois irmão; Plano B automático — busca isolada na
FCA da CVM quando o Plano A não acha; contenção — vínculo provisório
pela raiz até o CNPJ chegar. Também cobre o universo completo do
sistema, o valor de mercado total da empresa (soma das classes) e a
quantidade de acionistas (dado da empresa). Tudo em SQLite em memória,
sem tocar no Neon.
"""
import unittest

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from services.empresas import (
    buscar_cnpj_isolado,
    confirmar_empresa_por_cnpj,
    documentos_da_empresa,
    ids_ativos_da_empresa,
    normalizar_cnpj,
    qtd_acoes_total_empresa,
    raiz_ticker,
    resolver_cnpj_ticker,
    universo_sistema,
    valor_mercado_total_empresa,
    vincular_ticker_a_empresa,
)

CNPJS_9 = {
    "BEES4": "28127603000178",
    "BRSR6": "92702067000196",
    "BSLI4": "00000208000100",
    "CLSC4": "83878892000155",
    "DEXP4": "02193750000152",
    "ISAE4": "02998611000104",
    "POMO4": "88611835000129",
    "SANB4": "90400888000142",
    "SAPR4": "76484013000145",
}


def _engine():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY,"
            " ticker TEXT UNIQUE, cnpj TEXT, tipo TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE empresas (id INTEGER PRIMARY KEY,"
            " cnpj TEXT UNIQUE, nome TEXT NOT NULL, raiz TEXT,"
            " valor_mercado_total NUMERIC(28,2), qtd_acoes_total INTEGER,"
            " qtd_acionistas INTEGER,"
            " fonte TEXT, situacao TEXT, evidencia TEXT,"
            " criado_em TIMESTAMP, atualizado_em TIMESTAMP)")
        conn.exec_driver_sql(
            "CREATE TABLE empresa_ativos (id INTEGER PRIMARY KEY,"
            " empresa_id INTEGER NOT NULL, ativo_id INTEGER NOT NULL,"
            " fonte TEXT, evidencia TEXT, criado_em TIMESTAMP,"
            " UNIQUE(empresa_id, ativo_id), UNIQUE(ativo_id))")
        conn.exec_driver_sql(
            "CREATE TABLE cadastro_cnpj_acoes (ticker TEXT PRIMARY KEY,"
            " cnpj TEXT NOT NULL)")
        conn.exec_driver_sql(
            "CREATE TABLE cadastro_cnpj_fiis (ticker TEXT PRIMARY KEY,"
            " cnpj TEXT NOT NULL)")
        conn.exec_driver_sql(
            "CREATE TABLE documentos_qualitativos (id INTEGER PRIMARY KEY,"
            " ativo_id INTEGER, empresa_id INTEGER, data_publicacao DATE,"
            " tipo_documento TEXT, url_pdf TEXT, assunto TEXT,"
            " status_processamento TEXT)")
    return engine


def _inserir_ativo(sessao, ticker, cnpj=None, tipo="ACAO"):
    sessao.execute(
        text("INSERT INTO ativos (ticker, cnpj, tipo)"
             " VALUES (:ticker, :cnpj, :tipo)"),
        {"ticker": ticker, "cnpj": cnpj, "tipo": tipo})
    sessao.commit()


class NormalizarCnpjTest(unittest.TestCase):
    def test_formatado_vira_so_digitos(self):
        # (e) normalização de CNPJ
        self.assertEqual(normalizar_cnpj("33.000.167/0001-01"),
                         "33000167000101")
        self.assertEqual(normalizar_cnpj("33000167000101"),
                         "33000167000101")
        self.assertEqual(normalizar_cnpj("60.746.948/0001-12"),
                         "60746948000112")

    def test_invalido_vira_none(self):
        self.assertIsNone(normalizar_cnpj(None))
        self.assertIsNone(normalizar_cnpj("PENDENTE-RENT4"))
        self.assertIsNone(normalizar_cnpj("123"))
        self.assertIsNone(normalizar_cnpj(""))

    def test_raiz_ticker(self):
        self.assertEqual(raiz_ticker("PETR3"), "PETR")
        self.assertEqual(raiz_ticker("petr4"), "PETR")
        self.assertEqual(raiz_ticker("SANB11"), "SANB")
        self.assertIsNone(raiz_ticker("AB"))


class VinculoAutomaticoTest(unittest.TestCase):
    def test_ticker_novo_com_cnpj_existente_vincula_sem_duplicar(self):
        # (a) PETR3 cria a empresa; PETR4 (mesmo CNPJ) vincula à mesma.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "PETR4", "33000167000101")
            eid1 = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            eid2 = vincular_ticker_a_empresa(
                sessao, "PETR4", cnpj="33000167000101")
            total = sessao.execute(
                text("SELECT COUNT(*) FROM empresas")).scalar()
            links = sessao.execute(
                text("SELECT COUNT(*) FROM empresa_ativos")).scalar()
        self.assertIsNotNone(eid1)
        self.assertEqual(eid2, eid1)
        self.assertEqual(total, 1)
        self.assertEqual(links, 2)

    def test_ticker_novo_com_cnpj_novo_cria_empresa(self):
        # (b) CNPJ novo cria a empresa.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "VALE3", "33592548000179")
            eid = vincular_ticker_a_empresa(
                sessao, "VALE3", cnpj="33592548000179", nome="VALE")
            nome = sessao.execute(
                text("SELECT nome FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
        self.assertIsNotNone(eid)
        self.assertEqual(nome, "VALE")

    def test_ticker_sem_cnpj_vincula_quando_cnpj_chega(self):
        # (c) ticker sem CNPJ entra NULL e é vinculado quando o CNPJ chega.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA3", None)
            eid = vincular_ticker_a_empresa(sessao, "NOVA3", cnpj=None)
            self.assertIsNotNone(eid)
            cnpj_antes = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
            self.assertIsNone(cnpj_antes)
            status, eid2 = confirmar_empresa_por_cnpj(
                sessao, "NOVA3", "11111111000111")
            cnpj_depois = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid2}).scalar()
        self.assertEqual(status, "confirmado")
        self.assertEqual(eid2, eid)
        self.assertEqual(cnpj_depois, "11111111000111")

    def test_vincular_e_idempotente(self):
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            eid1 = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            eid2 = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            links = sessao.execute(
                text("SELECT COUNT(*) FROM empresa_ativos")).scalar()
        self.assertEqual(eid2, eid1)
        self.assertEqual(links, 1)


class ResolverCnpjTest(unittest.TestCase):
    def test_resolve_pelo_cadastro(self):
        # Plano A (a): cadastro local.
        engine = _engine()
        with Session(engine) as sessao:
            sessao.execute(
                text("INSERT INTO cadastro_cnpj_acoes (ticker, cnpj)"
                     " VALUES ('PETR4', '33000167000101')"))
            sessao.commit()
            self.assertEqual(
                resolver_cnpj_ticker(sessao, "PETR4", "ACAO"),
                "33000167000101")

    def test_resolve_pelo_irmao(self):
        # Plano A (b): irmão com a mesma raiz já tem o CNPJ.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "PETR4", None)
            self.assertEqual(
                resolver_cnpj_ticker(sessao, "PETR4", "ACAO"),
                "33000167000101")

    def test_sem_fonte_retorna_none(self):
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA3", None)
            self.assertIsNone(resolver_cnpj_ticker(sessao, "NOVA3", "ACAO"))


class PlanoBTest(unittest.TestCase):
    def test_ticker_sem_cnpj_com_irmao_vincula_pela_raiz_na_hora(self):
        # (g) ticker novo sem CNPJ mas com irmão vincula na hora pela
        # raiz e herda os dados (documentos da empresa).
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            eid_petr = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            sessao.execute(
                text("INSERT INTO documentos_qualitativos"
                     " (id, ativo_id, empresa_id, data_publicacao,"
                     " tipo_documento, url_pdf, assunto,"
                     " status_processamento) VALUES"
                     " (10, 1, :empresa_id, '2026-11-01', 'Relatorio',"
                     " 'http://x', 'doc', 'SALVO_DRIVE')"),
                {"empresa_id": eid_petr})
            sessao.commit()
            _inserir_ativo(sessao, "PETR4", None)
            eid4 = vincular_ticker_a_empresa(sessao, "PETR4", cnpj=None)
            docs = documentos_da_empresa(sessao, "PETR4")
        self.assertEqual(eid4, eid_petr)
        self.assertEqual([d["id"] for d in docs], [10])

    def test_ticker_sem_cnpj_sem_irmao_provisorio_e_confirmado(self):
        # (h) ticker novo sem CNPJ e sem irmão fica vinculado por raiz
        # (provisório) e é confirmado quando o CNPJ chega.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA3", None)
            eid = vincular_ticker_a_empresa(sessao, "NOVA3", cnpj=None)
            situacao = sessao.execute(
                text("SELECT situacao FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
            self.assertEqual(situacao, "pendente")
            status, eid2 = confirmar_empresa_por_cnpj(
                sessao, "NOVA3", "11111111000111")
            cnpj = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid2}).scalar()
        self.assertEqual(status, "confirmado")
        self.assertEqual(eid2, eid)
        self.assertEqual(cnpj, "11111111000111")

    def test_divergencia_raiz_x_cnpj_registra_e_nao_duplica(self):
        # Raiz e CNPJ apontam para empresas com CNPJs reais diferentes:
        # vincula pelo CNPJ (autoritativo) e registra divergência — a
        # empresa da raiz não é apagada nem duplicada.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            _inserir_ativo(sessao, "PETR9", "99999999000199")
            eid9 = vincular_ticker_a_empresa(
                sessao, "PETR9", cnpj="99999999000199")
            total = sessao.execute(
                text("SELECT COUNT(*) FROM empresas")).scalar()
            cnpj9 = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid9}).scalar()
        self.assertEqual(total, 2)
        self.assertEqual(cnpj9, "99999999000199")

    def test_merge_de_provisoria_quando_empresa_real_ja_existe(self):
        # Caso real EMBJ3/EMBR3 (mesma empresa, raízes diferentes): o
        # ticker chega sem CNPJ (provisória EMBR), o CNPJ chega depois e
        # a empresa real (EMBJ) já existe — o vínculo é confirmado por
        # merge, não é divergência.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "EMBJ3", "07689002000189")
            eid_real = vincular_ticker_a_empresa(
                sessao, "EMBJ3", cnpj="07689002000189", nome="EMBRAER")
            _inserir_ativo(sessao, "EMBR3", None)
            eid_prov = vincular_ticker_a_empresa(sessao, "EMBR3", cnpj=None)
            self.assertNotEqual(eid_prov, eid_real)
            status, eid2 = confirmar_empresa_por_cnpj(
                sessao, "EMBR3", "07689002000189")
            ids = ids_ativos_da_empresa(sessao, 2)
        self.assertEqual(status, "confirmado")
        self.assertEqual(eid2, eid_real)
        self.assertEqual(ids, [1, 2])


class DocumentosPorEmpresaTest(unittest.TestCase):
    def test_documento_da_empresa_aparece_para_todos_os_tickers(self):
        # (d) documento associado à empresa aparece para todos os
        # tickers dela — inclusive o que não o "possui" em ativo_id.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "PETR4", "33000167000101")
            eid = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            vincular_ticker_a_empresa(sessao, "PETR4", cnpj="33000167000101")
            sessao.execute(
                text("INSERT INTO documentos_qualitativos"
                     " (id, ativo_id, empresa_id, data_publicacao,"
                     " tipo_documento, url_pdf, assunto,"
                     " status_processamento) VALUES"
                     " (10, 1, :empresa_id, '2026-11-01', 'Relatorio',"
                     " 'http://x', 'doc', 'SALVO_DRIVE')"),
                {"empresa_id": eid})
            sessao.commit()
            docs3 = documentos_da_empresa(sessao, "PETR3")
            docs4 = documentos_da_empresa(sessao, "PETR4")
            docs_vale = documentos_da_empresa(sessao, "VALE3")
        self.assertEqual([d["id"] for d in docs3], [10])
        self.assertEqual([d["id"] for d in docs4], [10])
        self.assertEqual(docs_vale, [])

    def test_ids_ativos_da_empresa_sem_vinculo_usa_cnpj_ou_raiz(self):
        # Sem vínculo ainda, o fallback usa o CNPJ (mesmo formatado) ou
        # a raiz para agrupar os tickers da mesma empresa.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "BBDC3", "60.746.948/0001-12")
            _inserir_ativo(sessao, "BBDC4", "60746948000112")
            _inserir_ativo(sessao, "VALE3", "33592548000179")
            ids = ids_ativos_da_empresa(sessao, 1)
        self.assertEqual(ids, [1, 2])


class Cnpjs9Test(unittest.TestCase):
    def test_os_9_cnpjs_batem_com_o_irmao(self):
        # (f) os 9 CNPJs a preencher (migração 0039) são os do cadastro e
        # batem com o ticker irmão já no sistema.
        engine = _engine()
        with Session(engine) as sessao:
            for ticker, cnpj in CNPJS_9.items():
                raiz = ticker[:4]
                irmao = [t for t in CNPJS_9 if t[:4] == raiz and t != ticker]
                # O irmão é o ticker ON da mesma raiz (ex.: BSLI3 p/ BSLI4).
                # Simula o irmão já no sistema com o mesmo CNPJ.
                irmao_ticker = f"{raiz}3" if ticker.endswith("4") else f"{raiz}4"
                if ticker == "BRSR6":
                    irmao_ticker = "BRSR3"
                if ticker == "SANB4":
                    irmao_ticker = "SANB3"
                _inserir_ativo(sessao, irmao_ticker, cnpj)
                _inserir_ativo(sessao, ticker, None)
                sessao.execute(
                    text("INSERT INTO cadastro_cnpj_acoes (ticker, cnpj)"
                         " VALUES (:ticker, :cnpj)"),
                    {"ticker": ticker, "cnpj": cnpj})
                sessao.commit()
                resolvido = resolver_cnpj_ticker(sessao, ticker, "ACAO")
                self.assertEqual(resolvido, cnpj,
                                 f"{ticker}: esperado {cnpj}, achado {resolvido}")
                eid = vincular_ticker_a_empresa(sessao, ticker, cnpj=resolvido)
                self.assertIsNotNone(eid, ticker)
class ColetorFCAFake:
    """Coletor fake com dataframes FCA mínimos (mesmo layout oficial)."""

    def __init__(self, tickers_cnpj, falhar=False):
        self.tickers_cnpj = dict(tickers_cnpj)
        self.falhar = falhar
        self.chamadas = 0

    def baixar_dataframes(self, ano):
        self.chamadas += 1
        if self.falhar:
            raise ConnectionError("FCA indisponível")
        geral = pd.DataFrame([
            {"CNPJ_Companhia": cnpj, "Nome_Empresarial": f"Empresa {t}"}
            for t, cnpj in self.tickers_cnpj.items()])
        valores = pd.DataFrame([
            {"CNPJ_Companhia": cnpj, "Codigo_Negociacao": ticker,
             "Valor_Mobiliario": "Ações Ordinárias", "Mercado": "Bolsa",
             "Data_Fim_Negociacao": ""}
            for ticker, cnpj in self.tickers_cnpj.items()])
        return geral, valores, "fake://fca"


class BuscaIsoladaTest(unittest.TestCase):
    def test_plano_b_busca_isolada_resolve_cnpj_e_vincula(self):
        # (ii) ticker sem empresa no sistema (sem cadastro, sem irmão)
        # resolve o CNPJ pela busca isolada na FCA e vincula na hora.
        engine = _engine()
        # CNPJ fictício com dígitos verificadores válidos: o
        # `extrair_cadastro` usa `cnpj_valido` e rejeitaria um CNPJ
        # inventado sem dígitos válidos.
        coletor = ColetorFCAFake({"NOVA3": "11222333000181"})
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA3", None)
            cnpj = resolver_cnpj_ticker(sessao, "NOVA3", "ACAO",
                                        coletor=coletor)
            self.assertEqual(cnpj, "11222333000181")
            eid = vincular_ticker_a_empresa(sessao, "NOVA3", cnpj=cnpj)
            cnpj_empresa = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
        self.assertEqual(cnpj_empresa, "11222333000181")
        self.assertGreater(coletor.chamadas, 0)

    def test_plano_b_falha_vincula_pela_raiz_e_confirma_quando_cnpj_chega(self):
        # (iii) ticker sem empresa no sistema e com a busca isolada
        # falhando fica vinculado pela raiz e é confirmado quando o
        # CNPJ chega (sync semanal/backfill).
        engine = _engine()
        coletor = ColetorFCAFake({}, falhar=True)
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA3", None)
            cnpj = resolver_cnpj_ticker(sessao, "NOVA3", "ACAO",
                                        coletor=coletor)
            self.assertIsNone(cnpj)
            eid = vincular_ticker_a_empresa(sessao, "NOVA3", cnpj=None)
            situacao = sessao.execute(
                text("SELECT situacao FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
            self.assertEqual(situacao, "pendente")
            status, eid2 = confirmar_empresa_por_cnpj(
                sessao, "NOVA3", "11111111000111")
            cnpj_empresa = sessao.execute(
                text("SELECT cnpj FROM empresas WHERE id=:id"),
                {"id": eid2}).scalar()
        self.assertEqual(status, "confirmado")
        self.assertEqual(eid2, eid)
        self.assertEqual(cnpj_empresa, "11111111000111")

    def test_busca_isolada_nao_tenta_fii(self):
        # O FCA é o registro de companhias abertas: FII não passa pela
        # busca isolada (usa cadastro próprio + raiz).
        engine = _engine()
        coletor = ColetorFCAFake({"NOVA11": "11222333000181"}, falhar=True)
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "NOVA11", None, tipo="FII")
            cnpj = resolver_cnpj_ticker(sessao, "NOVA11", "FII",
                                        coletor=coletor)
        self.assertIsNone(cnpj)
        self.assertEqual(coletor.chamadas, 0)

    def test_buscar_cnpj_isolado_rejeita_ticker_invalido(self):
        self.assertIsNone(buscar_cnpj_isolado("AB"))
        self.assertIsNone(buscar_cnpj_isolado(None))
        self.assertIsNone(buscar_cnpj_isolado("NOVA3", coletor=ColetorFCAFake(
            {"OUTR3": "22222222000122"})))


class UniversoSistemaTest(unittest.TestCase):
    def test_universo_traz_todos_os_tickers_por_classe(self):
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR4", "33000167000101")
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "MXRF11", "12345678000199", tipo="FII")
            _inserir_ativo(sessao, "ASAI3", None)
            universo = universo_sistema(sessao)
        self.assertEqual(universo, {
            "acoes": ["ASAI3", "PETR3", "PETR4"],
            "fiis": ["MXRF11"],
        })

    def test_universo_vazio_sem_erro(self):
        engine = _engine()
        with Session(engine) as sessao:
            self.assertEqual(universo_sistema(sessao),
                             {"acoes": [], "fiis": []})


class ValorMercadoTest(unittest.TestCase):
    def test_valor_total_lido_da_empresa(self):
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            eid = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            self.assertIsNone(valor_mercado_total_empresa(sessao, eid))
            sessao.execute(
                text("UPDATE empresas SET valor_mercado_total=:v WHERE id=:id"),
                {"v": 557_480_251_328.0, "id": eid})
            sessao.commit()
            self.assertEqual(valor_mercado_total_empresa(sessao, eid),
                             557_480_251_328.0)
            self.assertIsNone(valor_mercado_total_empresa(sessao, 9999))
            self.assertIsNone(valor_mercado_total_empresa(sessao, None))

    def test_total_acoes_fica_uma_vez_na_empresa(self):
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "PETR4", "33000167000101")
            eid = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            vincular_ticker_a_empresa(sessao, "PETR4",
                                      cnpj="33000167000101")
            self.assertIsNone(qtd_acoes_total_empresa(sessao, eid))
            sessao.execute(
                text("UPDATE empresas SET qtd_acoes_total=:q WHERE id=:id"),
                {"q": 12_888_700_000, "id": eid})
            sessao.commit()
            self.assertEqual(qtd_acoes_total_empresa(sessao, eid),
                             12_888_700_000)
            n_empresas = sessao.execute(
                text("SELECT COUNT(*) FROM empresas")).scalar()
        # Um só registro do total, herdado pelos dois tickers.
        self.assertEqual(n_empresas, 1)

    def test_acionistas_fica_na_empresa_e_nao_soma_por_ticker(self):
        # Quantidade de acionistas é dado da empresa: uma coluna só em
        # `empresas`, sem coluna por ticker — não há como somar.
        engine = _engine()
        with Session(engine) as sessao:
            _inserir_ativo(sessao, "PETR3", "33000167000101")
            _inserir_ativo(sessao, "PETR4", "33000167000101")
            eid = vincular_ticker_a_empresa(
                sessao, "PETR3", cnpj="33000167000101", nome="PETROBRAS")
            vincular_ticker_a_empresa(sessao, "PETR4",
                                      cnpj="33000167000101")
            sessao.execute(
                text("UPDATE empresas SET qtd_acionistas=:q WHERE id=:id"),
                {"q": 500_000, "id": eid})
            sessao.commit()
            qtd = sessao.execute(
                text("SELECT qtd_acionistas FROM empresas WHERE id=:id"),
                {"id": eid}).scalar()
            n_empresas = sessao.execute(
                text("SELECT COUNT(*) FROM empresas")).scalar()
        self.assertEqual(qtd, 500_000)
        self.assertEqual(n_empresas, 1)


if __name__ == "__main__":
    unittest.main()

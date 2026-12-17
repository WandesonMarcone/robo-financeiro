import unittest
from datetime import date
from unittest.mock import patch

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from services.cadastro_cnpj_oficial import (
    cnpj_valido, extrair_cadastro, combinar_mapas_oficiais,
    preencher_cnpj_ativos, sincronizar,
)

class TestCadastroCNPJ(unittest.TestCase):
    def test_digitos(self):
        self.assertEqual(cnpj_valido("33.000.167/0001-01"),"33000167000101")
        self.assertEqual(cnpj_valido("05.878.397/0001-32"),"05878397000132")
        self.assertIsNone(cnpj_valido("31.628.739/0001-04"))
        self.assertIsNone(cnpj_valido("00000000000000"))

    def test_multiplas_classes_e_ambiguos(self):
        geral=pd.DataFrame([{"CNPJ_Companhia":c,"Nome_Empresarial":n} for c,n in [("33.000.167/0001-01","Petrobras"),("05.878.397/0001-32","Allos")]])
        valores=pd.DataFrame([{"CNPJ_Companhia":c,"Codigo_Negociacao":t,"Valor_Mobiliario":"Ações Ordinárias","Mercado":"Bolsa","Data_Fim_Negociacao":fim} for c,t,fim in [
            ("33.000.167/0001-01","PETR3",""),("33.000.167/0001-01","PETR4",""),
            ("05.878.397/0001-32","ALOS3",""),("05.878.397/0001-32","ANTG3","2020-01-01"),
            ("33.000.167/0001-01","AMBG3",""),("05.878.397/0001-32","AMBG3","")]])
        mapa, ambiguos=extrair_cadastro(geral,valores)
        self.assertEqual(mapa["PETR3"]["cnpj"],mapa["PETR4"]["cnpj"])
        self.assertNotIn("ANTG3",mapa)
        self.assertEqual(ambiguos,["AMBG3"])

    def test_layout_real_prioriza_valor_mobiliario(self):
        geral=pd.DataFrame([{"CNPJ_Companhia":"33.000.167/0001-01","Nome_Empresarial":"Petrobras"}])
        valores=pd.DataFrame([{"CNPJ_Companhia":"33.000.167/0001-01","Codigo_Negociacao":"PETR4","Valor_Mobiliario":"Ações Preferenciais","Tipo":"Outro","Mercado":"Bolsa","Data_Fim_Negociacao":float("nan")}])
        mapa,_=extrair_cadastro(geral,valores)
        self.assertEqual(mapa["PETR4"]["cnpj"],"33000167000101")

    def test_historico_oficial_preenche_ausencia_sem_substituir_atual(self):
        atual = {"PETR4": {"cnpj": "33000167000101"}}
        anterior = {
            "PETR4": {"cnpj": "00000000000000"},
            "AZZA3": {"cnpj": "12345678000199"},
        }
        mapa, referencias, ambiguos = combinar_mapas_oficiais([
            (2026, atual, set(), "fca-2026"),
            (2025, anterior, set(), "fca-2025"),
        ])
        self.assertEqual(mapa["PETR4"]["cnpj"], "33000167000101")
        self.assertEqual(mapa["AZZA3"]["cnpj"], "12345678000199")
        self.assertEqual(referencias["AZZA3"]["ano"], 2025)
        self.assertFalse(ambiguos)

    def test_ambiguidade_nunca_usa_historico_como_chute(self):
        mapa, referencias, _ = combinar_mapas_oficiais([
            (2026, {}, {"TEST3"}, "fca-2026"),
            (2025, {"TEST3": {"cnpj": "12345678000199"}}, set(), "fca-2025"),
        ])
        self.assertNotIn("TEST3", mapa)
        self.assertNotIn("TEST3", referencias)


def _engine_com_ativos_e_cadastro():
    # Schema pós-migração 0039: o CNPJ é único por EMPRESA, não por
    # ticker — por isso NÃO há UNIQUE em `cnpj` (ON e PN da mesma
    # emissora guardam o mesmo CNPJ).
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker TEXT UNIQUE,"
            " cnpj TEXT, tipo TEXT)")
    return engine


class TestPreencherCnpjAtivos(unittest.TestCase):
    def test_preenche_nulos_quando_cadastro_tem_o_cnpj(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('PETR3', NULL, 'ACAO'), ('VALE3', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "VALE3": "33592510000154"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
        self.assertEqual(atualizados, ["PETR3", "VALE3"])
        self.assertEqual(linhas["PETR3"], "33000167000101")
        self.assertEqual(linhas["VALE3"], "33592510000154")

    def test_on_pn_recebem_o_mesmo_cnpj_e_segunda_passada_nao_muda_nada(self):
        # Modelo por empresa (migração 0039): o CNPJ é único por EMPRESA,
        # não por ticker — ON e PN da mesma emissora recebem o MESMO CNPJ.
        # A regra antiga ("só um ticker por CNPJ") foi revertida.
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('PETR3', NULL, 'ACAO'), ('PETR4', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "PETR4": "33000167000101"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
            segunda = preencher_cnpj_ativos(sessao, {
                "PETR3": "33000167000101", "PETR4": "33000167000101"})
        self.assertEqual(atualizados, ["PETR3", "PETR4"])
        self.assertEqual(linhas["PETR3"], "33000167000101")
        self.assertEqual(linhas["PETR4"], "33000167000101")
        self.assertEqual(segunda, [])

    def test_marcador_pendente_e_substituido_quando_o_cnpj_esta_livre(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('KNCR11', 'PENDENTE-KNCR11', 'FII')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "KNCR11": "16706958000132"})
            cnpj = sessao.execute(
                text("SELECT cnpj FROM ativos WHERE ticker='KNCR11'")).scalar()
        self.assertEqual(atualizados, ["KNCR11"])
        self.assertEqual(cnpj, "16706958000132")

    def test_nao_toca_cnpj_real_e_marcador_da_mesma_empresa_e_preenchido(self):
        # Modelo por empresa (migração 0039): RENT4 é a mesma empresa que
        # RENT3 (Localiza), então recebe o MESMO CNPJ — o marcador
        # PENDENTE-RENT4 era um artefato da regra antiga ("um ticker por
        # CNPJ", migração 0020) e é resolvido pelo modelo por empresa.
        # DIVER3 mantém o CNPJ real (nunca é sobrescrito).
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('RENT3', '16670085000155', 'ACAO'),"
                " ('RENT4', 'PENDENTE-RENT4', 'ACAO'),"
                " ('DIVER3', '11111111000111', 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "RENT4": "16670085000155", "DIVER3": "22222222000122"})
            linhas = dict(sessao.execute(
                text("SELECT ticker, cnpj FROM ativos")).all())
        self.assertEqual(atualizados, ["RENT4"])
        self.assertEqual(linhas["RENT4"], "16670085000155")
        self.assertEqual(linhas["DIVER3"], "11111111000111")

    def test_cnpj_invalido_ou_ausente_e_ignorado(self):
        engine = _engine_com_ativos_e_cadastro()
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, cnpj, tipo) VALUES"
                " ('TEST3', NULL, 'ACAO')")
        with Session(engine) as sessao:
            atualizados = preencher_cnpj_ativos(sessao, {
                "TEST3": "123", "FALTA3": "33000167000101"})
            cnpj = sessao.execute(
                text("SELECT cnpj FROM ativos WHERE ticker='TEST3'")).scalar()
        self.assertEqual(atualizados, [])
        self.assertIsNone(cnpj)


class _ResultadoFake:
    def __init__(self, linhas):
        self._linhas = linhas

    def mappings(self):
        return self._linhas


class _SessaoFake:
    """Sessão mínima: devolve o cadastro anterior e registra commits."""

    def __init__(self, anteriores):
        self._anteriores = anteriores
        self.commits = 0
        self.executados = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, comando, parametros=None):
        self.executados.append(str(comando))
        if "FROM cadastro_cnpj_acoes" in str(comando):
            return _ResultadoFake(self._anteriores)
        return _ResultadoFake([])

    def commit(self):
        self.commits += 1


class _ColetorFake:
    """FCA saudável: traz PETR4 (já confirmado), nunca os pendentes."""

    def __init__(self, com_vinculos=True):
        self.com_vinculos = com_vinculos
        self.anos = []

    def baixar_dataframes(self, ano):
        self.anos.append(ano)
        geral = pd.DataFrame([{
            "CNPJ_Companhia": "33.000.167/0001-01",
            "Nome_Empresarial": "Petrobras",
        }]) if self.com_vinculos else pd.DataFrame(
            columns=["CNPJ_Companhia", "Nome_Empresarial"])
        valores = pd.DataFrame([{
            "CNPJ_Companhia": "33.000.167/0001-01",
            "Codigo_Negociacao": "PETR4",
            "Valor_Mobiliario": "Ações Preferenciais",
            "Mercado": "Bolsa", "Data_Fim_Negociacao": "",
        }]) if self.com_vinculos else pd.DataFrame(columns=[
            "CNPJ_Companhia", "Codigo_Negociacao", "Valor_Mobiliario",
            "Mercado", "Data_Fim_Negociacao"])
        return geral, valores, f"fca-{ano}"


class TestSincronizarSemCorrespondencias(unittest.TestCase):
    """Regressão de 16/12/2026: pendentes CSNA3/RAIZ55 fora do mapa FCA
    por ticker faziam sincronizar() levantar
    FCA_sem_correspondencias_no_universo toda noite (2 tentativas da
    fonte). Fonte saudável sem correspondência não é falha: retorna
    nao_localizados sem escrever. Falha real de fonte (nenhum vínculo
    válido) continua exceção."""

    def _sincronizar(self, coletor):
        anteriores = [{"ticker": "PETR4", "cnpj": "33000167000101",
                       "nome_emissor": "Petrobras"}]
        sessoes = []

        def fabrica():
            sessao = _SessaoFake(anteriores)
            sessoes.append(sessao)
            return sessao

        with patch("services.universo_acoes.ler_planilha",
                   return_value={"PETR4", "CSNA3", "RAIZ55"}), \
                patch("services.universo_acoes.sincronizar_universo",
                      return_value=[]):
            resultado = sincronizar(
                session_factory=fabrica, planilha=object(),
                coletor=coletor, hoje=date(2026, 12, 16))
        return resultado, sessoes

    def test_sem_correspondencias_retorna_nao_localizados_sem_levantar(self):
        resultado, sessoes = self._sincronizar(_ColetorFake())
        self.assertEqual(resultado["nao_localizados"], ["CSNA3", "RAIZ55"])
        self.assertEqual(resultado["novos"], 0)
        self.assertEqual(resultado["universo"], 3)
        self.assertEqual(resultado["confirmados"], 1)
        self.assertEqual(resultado["alterados"], [])
        self.assertEqual(resultado["ambiguos"], [])
        self.assertEqual(resultado["falhas_fontes"], [])
        self.assertEqual(resultado["cnpj_ativos_atualizados"], [])
        self.assertEqual(resultado["catalogo"], {"catalogo_afetado": 0})
        self.assertTrue(resultado["fontes_consultadas"])
        # Sem escrita: só a sessão inicial (universo + leitura do
        # cadastro); nenhuma segunda sessão de gravação foi aberta.
        self.assertEqual(len(sessoes), 1)

    def test_fonte_sem_vinculos_validos_continua_excecao(self):
        with self.assertRaisesRegex(ValueError, "FCA_sem_vinculos_validos"):
            self._sincronizar(_ColetorFake(com_vinculos=False))

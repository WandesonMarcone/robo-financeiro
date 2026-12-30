"""Reconciliação planilha×ativos: órfão aprovado ganha linha na planilha.

Antes: a linha só era criada pela descoberta do garimpo, que exige o
filtro de valor (``eh_oportunidade_*``). Aprovado pelo Radar e reprovado
no filtro = órfão para sempre (20 ações + RZTR11 em 16/12/2026). Estes
testes falham no código antigo: órfã fora do filtro entra, teto de
novatas é compartilhado com prioridade da reconciliação, sem cotação
(BSLI3/BSLI4) fica fora e listado, sem identidade FCA fica fora e
logada, RZTR11 entra com Tipo/Setor do catálogo verificado, a rodada
segue sem Fundamentus e sem Neon, reconciliada não conta no teto
diário, e o backfill manual fecha a fila de uma vez com backup antes
de escrever, validação e rollback.
"""
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytz
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from modules.scraper_acoes import rodar_garimpo_acoes
from modules.scraper_fiis import rodar_garimpo_fiis
from services.reconciliacao_planilha import buscar_orfaos, orfaos_da_planilha

FUSO = pytz.timezone("America/Sao_Paulo")
AGORA = FUSO.localize(datetime(2026, 12, 16, 11, 0))
AGORA_SP = "16/12 11:00"


def _indice_coluna(letras):
    indice = 0
    for letra in letras:
        indice = indice * 26 + (ord(letra) - ord("A") + 1)
    return indice - 1


class _Aba:
    def __init__(self, linhas, formulas=None, nome="BD_Acoes"):
        self.nome = nome
        self.linhas = [list(linha) for linha in linhas]
        self.formulas = formulas
        self.batch_updates = []
        self.batch_clears = []

    def get_all_values(self, value_render_option=None):
        if value_render_option == "FORMULA" and self.formulas is not None:
            return [list(linha) for linha in self.formulas]
        return [list(linha) for linha in self.linhas]

    def append_row(self, valores):
        self.linhas.append(list(valores))

    def _garantir(self, linha, coluna):
        while len(self.linhas) < linha:
            self.linhas.append([])
        while len(self.linhas[linha - 1]) <= coluna:
            self.linhas[linha - 1].append("")

    def batch_update(self, updates):
        self.batch_updates.append(updates)
        for update in updates:
            casamento = re.fullmatch(r"([A-Z]+)(\d+)", update["range"])
            coluna = _indice_coluna(casamento.group(1))
            linha = int(casamento.group(2))
            self._garantir(linha, coluna)
            self.linhas[linha - 1][coluna] = update["values"][0][0]
            # O gspread real reescreve o range com o prefixo da aba ao
            # escrever; foi isso que zerou `criadas` em 16/12/2026.
            update["range"] = f"'{self.nome}'!{update['range']}"
        return True

    def batch_clear(self, faixas):
        self.batch_clears.append(faixas)
        for faixa in faixas:
            inicio, fim = faixa.split(":")
            col_ini = _indice_coluna(re.match(r"[A-Z]+", inicio).group())
            col_fim = _indice_coluna(re.match(r"[A-Z]+", fim).group())
            linha = int(re.search(r"\d+", inicio).group())
            self._garantir(linha, col_fim)
            for coluna in range(col_ini, col_fim + 1):
                self.linhas[linha - 1][coluna] = ""
        return True

    def tickers(self):
        return [linha[0] for linha in self.linhas[1:]
                if linha and str(linha[0]).strip()]


class _Planilha:
    def __init__(self, acoes, fiis, formulas_acoes=None, formulas_fiis=None):
        self.abas = {
            "BD_Acoes": _Aba([["Ticker"]] + [[t] for t in acoes],
                             formulas=formulas_acoes, nome="BD_Acoes"),
            "BD_FIIs": _Aba([["Ticker"]] + [[t] for t in fiis],
                            formulas=formulas_fiis, nome="BD_FIIs"),
            "BD_Logs": _Aba([["quando", "onde", "erro"]], nome="BD_Logs"),
        }

    def worksheet(self, nome):
        return self.abas[nome]


def _html_acoes(linhas):
    """linhas: (ticker, cotacao, pl, pvp, dy, roe, liquidez) em texto BR."""
    corpo = "".join(
        "<tr>" + "".join(f"<td>{celula}</td>" for celula in linha) + "</tr>"
        for linha in linhas)
    return ("<table><tr><th>Papel</th><th>Cotação</th><th>P/L</th>"
            "<th>P/VP</th><th>Div.Yield</th><th>ROE</th>"
            f"<th>Liq.2meses</th></tr>{corpo}</table>")


def _html_fiis(linhas):
    """linhas: (ticker, cotacao, pvp, dy, liquidez, vacancia, segmento)."""
    corpo = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td>"
        "<td>{}</td><td>1.000.000.000</td><td>10</td><td>{}</td></tr>".format(
            *linha)
        for linha in linhas)
    return ("<table><tr><th>Papel</th><th>Cotação</th><th>P/VP</th>"
            "<th>Dividend Yield</th><th>Liquidez</th>"
            "<th>Vacância Média</th><th>Valor de Mercado</th>"
            f"<th>Qtd de imóveis</th><th>Segmento</th></tr>{corpo}</table>")


BOA_ACAO = ("10,00", "6,0", "1,00", "8,0", "15,0", "10.000.000")
RUIM_ACAO = ("10,00", "40,0", "3,00", "1,0", "2,0", "10.000.000")
BOA_FII = ("10,00", "0,95", "10,0", "10.000.000", "0,05", "Logística")
RUIM_FII = ("9,87", "1,30", "2,0", "10.000.000", "0,05", "Multicategoria")


def _resposta(html):
    return type("Resposta", (), {"text": html})()


def _consulta(orfaos, sem_cotacao=(), erro=None, cnpjs=None):
    return {"orfaos": list(orfaos), "sem_cotacao": list(sem_cotacao),
            "cnpjs": dict(cnpjs or {}),
            "data_referencia": None, "erro": erro}


def _celulas(updates):
    return {u["range"]: u["values"][0][0] for u in updates}


def _criadas(updates):
    return {u["values"][0][0]: u["range"] for u in updates
            if re.fullmatch(r"A\d+", u["range"])}


class ServicoReconciliacaoTest(unittest.TestCase):
    def _engine(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY,"
                " ticker TEXT UNIQUE, cnpj TEXT, tipo TEXT)")
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cotacoes_eod (data_referencia DATE,"
                " classe TEXT, ticker TEXT, fechamento NUMERIC)")
            conn.exec_driver_sql(
                "INSERT INTO ativos (ticker, tipo, cnpj) VALUES"
                " ('PETR4','ACAO',NULL), ('ASAI3','ACAO','06057223000171'),"
                " ('MGLU3','ACAO',NULL),"
                " ('BSLI3','ACAO',NULL), ('BSLI4','ACAO',NULL),"
                " ('VELH3','ACAO',NULL),"
                " ('MXRF11','FII',NULL), ('RZTR11','FII',NULL)")
            conn.exec_driver_sql(
                "INSERT INTO mercado_cotacoes_eod VALUES"
                " ('2026-12-15','ACAO','ASAI3',5.55),"
                " ('2026-12-15','ACAO','MGLU3',0),"
                " ('2026-12-14','ACAO','VELH3',3.10),"
                " ('2026-12-15','FII','RZTR11',9.87)")
        return engine

    def test_orfao_com_cotacao_entra_sem_cotacao_fica_listado(self):
        with Session(self._engine()) as sessao:
            resultado = orfaos_da_planilha(sessao, "ACAO", ["PETR4"])
        # ASAI3 tem fechamento > 0 na data mais recente. MGLU3 fechou 0,
        # VELH3 só tem cotação antiga e BSLI3/BSLI4 nenhuma: sem_cotacao.
        self.assertEqual(resultado["orfaos"], ["ASAI3"])
        self.assertEqual(resultado["sem_cotacao"],
                         ["BSLI3", "BSLI4", "MGLU3", "VELH3"])
        self.assertIsNone(resultado["erro"])
        # CNPJ de `ativos` acompanha a órfã para o fallback de
        # identidade; quem não tem CNPJ gravado não aparece no mapa.
        self.assertEqual(resultado["cnpjs"], {"ASAI3": "06057223000171"})

    def test_classe_separada_e_presente_na_aba_fora(self):
        with Session(self._engine()) as sessao:
            resultado = orfaos_da_planilha(sessao, "FII", ["MXRF11"])
            depois = orfaos_da_planilha(
                sessao, "FII", ["MXRF11", "RZTR11"])
        self.assertEqual(resultado["orfaos"], ["RZTR11"])
        # Idempotência: linha criada -> sai da fila sozinho.
        self.assertEqual(depois["orfaos"], [])
        self.assertEqual(depois["sem_cotacao"], [])

    def test_neon_indisponivel_lista_vazia_sem_excecao(self):
        def fabrica_quebrada():
            raise RuntimeError("neon fora")

        resultado = buscar_orfaos("ACAO", ["PETR4"],
                                  session_factory=fabrica_quebrada)
        self.assertEqual(resultado["orfaos"], [])
        self.assertEqual(resultado["sem_cotacao"], [])
        self.assertEqual(resultado["erro"], "RuntimeError")
        # Sessão sem as tabelas também não levanta.
        engine = create_engine("sqlite:///:memory:")
        with Session(engine) as sessao:
            resultado = orfaos_da_planilha(sessao, "ACAO", [])
        self.assertEqual(resultado["orfaos"], [])
        self.assertIsNotNone(resultado["erro"])


class _BaseGarimpo(unittest.TestCase):
    identidades = {}
    # CNPJ -> nome do emissor no FCA (fallback por CNPJ).
    identidades_por_cnpj = {}

    def _resolver_fake(self):
        identidades = self.identidades
        por_cnpj_mapa = self.identidades_por_cnpj

        class _Resolver:
            def __call__(self, ticker):
                return identidades.get(ticker)

            def por_cnpj(self, ticker, cnpj):
                from services.cadastro_cnpj_oficial import cnpj_valido
                cnpj = cnpj_valido(cnpj)
                if not cnpj or cnpj not in por_cnpj_mapa:
                    return None
                return {"ticker": ticker, "cnpj": cnpj,
                        "nome_emissor": por_cnpj_mapa[cnpj],
                        "classe": "ACAO",
                        "fonte_cadastro": "FCA_CVM_POR_CNPJ"}

        return lambda http_get=None: _Resolver()

    def _patches_acoes(self, html=None, erro_fundamentus=False):
        patches = [
            patch("modules.scraper_acoes.obter_carteira_popular",
                  return_value=[]),
            patch("modules.scraper_acoes.yf.Ticker"),
            patch("modules.scraper_acoes._registrar_novatas_no_universo"),
            patch("services.oportunidades_auditaveis."
                  "registrar_acoes_dataframe"),
            patch("services.capital_yahoo.observar", return_value=None),
            patch("modules.scraper_acoes.buscar_referencia_unitaria", return_value=None),
            patch("services.identidade_fundamentos_acoes.IdentidadeFCA",
                  self._resolver_fake()),
        ]
        if erro_fundamentus:
            patches.append(patch(
                "modules.scraper_acoes.get_request_with_retry",
                side_effect=TimeoutError("connect timeout")))
        else:
            patches.append(patch(
                "modules.scraper_acoes.get_request_with_retry",
                return_value=_resposta(html)))
        return patches

    def _rodar_acoes(self, planilha, consulta, html=None,
                     erro_fundamentus=False, **kwargs):
        patches = self._patches_acoes(html, erro_fundamentus)
        patches.append(patch(
            "services.reconciliacao_planilha.buscar_orfaos",
            return_value=consulta))
        mocks = [p.start() for p in patches]
        try:
            mocks[1].return_value.info = {"currentPrice": 10.0}
            saida = io.StringIO()
            with redirect_stdout(saida):
                resultado = rodar_garimpo_acoes(
                    planilha, AGORA, AGORA_SP, FUSO,
                    sleep=lambda s: None, **kwargs)
            return (*resultado, mocks[2], saida.getvalue())
        finally:
            for p in patches:
                p.stop()

    def _rodar_fiis(self, planilha, consulta, html=None,
                    erro_fundamentus=False, **kwargs):
        patches = [
            patch("modules.scraper_fiis.obter_carteira_popular",
                  return_value=[]),
            patch("modules.scraper_fiis.yf.Ticker"),
            patch("modules.scraper_fiis._registrar_novatos_fiis_no_universo"),
            patch("services.taxonomia_fiis_automatica."
                  "_tickers_manualmente_bloqueados", return_value=set()),
            patch("services.reconciliacao_planilha.buscar_orfaos",
                  return_value=consulta),
        ]
        if erro_fundamentus:
            patches.append(patch(
                "modules.scraper_fiis.get_request_with_retry",
                side_effect=TimeoutError("connect timeout")))
        else:
            patches.append(patch(
                "modules.scraper_fiis.get_request_with_retry",
                return_value=_resposta(html)))
        mocks = [p.start() for p in patches]
        try:
            mocks[1].return_value.info = {"currentPrice": 9.87}
            saida = io.StringIO()
            with redirect_stdout(saida):
                resultado = rodar_garimpo_fiis(
                    planilha, AGORA, AGORA_SP, FUSO,
                    sleep=lambda s: None, **kwargs)
            return (*resultado, mocks[2], saida.getvalue())
        finally:
            for p in patches:
                p.stop()


class GarimpoAcoesReconciliacaoTest(_BaseGarimpo):
    identidades = {
        "ASAI3": {"cnpj": "06057223000171", "nome_emissor": "Sendas"},
        "MGLU3": {"cnpj": "47960950000121", "nome_emissor": "Magazine"},
        "AAAA3": {"cnpj": "11111111000111", "nome_emissor": "Aaaa"},
        "BBBB3": {"cnpj": "22222222000122", "nome_emissor": "Bbbb"},
        "CCCC3": {"cnpj": "33333333000133", "nome_emissor": "Cccc"},
    }

    def test_orfa_fora_do_filtro_de_valor_entra_sem_contar_teto_diario(self):
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO)])
        updates, digest, _aba, registrar, _log = self._rodar_acoes(
            planilha, _consulta(["ASAI3"], sem_cotacao=["BSLI3"]), html)
        celulas = _celulas(updates)
        self.assertEqual(_criadas(updates), {"ASAI3": "A3"})
        self.assertEqual(celulas["AJ3"], "06057223000171")
        self.assertEqual(celulas["AH3"], "Sendas")
        # Reconciliada não registra no universo: teto diário intacto.
        registrar.assert_called_once_with([], AGORA)
        self.assertEqual(digest["reconciliacao"]["selecionadas"], ["ASAI3"])
        self.assertEqual(digest["reconciliacao"]["sem_cotacao"], ["BSLI3"])

    def test_teto_compartilhado_duas_reconciliadas_descoberta_zero(self):
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO),
                            ("MGLU3", *RUIM_ACAO), ("AAAA3", *BOA_ACAO),
                            ("BBBB3", *BOA_ACAO)])
        updates, _digest, _aba, registrar, _log = self._rodar_acoes(
            planilha, _consulta(["ASAI3", "MGLU3"]), html)
        self.assertEqual(set(_criadas(updates)), {"ASAI3", "MGLU3"})
        registrar.assert_called_once_with([], AGORA)

    def test_uma_reconciliada_descoberta_preenche_uma_vaga(self):
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO),
                            ("AAAA3", *BOA_ACAO), ("BBBB3", *BOA_ACAO)])
        updates, _digest, _aba, registrar, _log = self._rodar_acoes(
            planilha, _consulta(["ASAI3"]), html)
        criadas = set(_criadas(updates))
        self.assertEqual(len(criadas), 2)
        self.assertIn("ASAI3", criadas)
        descoberta = criadas - {"ASAI3"}
        self.assertTrue(descoberta <= {"AAAA3", "BBBB3"})
        # Só a descoberta conta no teto diário / dispara fundamentos.
        registrar.assert_called_once_with(list(descoberta), AGORA)

    def test_sem_identidade_fca_nao_entra_e_fica_logada(self):
        self.identidades = {"MGLU3": self.identidades["MGLU3"]}
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO),
                            ("MGLU3", *RUIM_ACAO)])
        updates, digest, _aba, _registrar, log = self._rodar_acoes(
            planilha, _consulta(["ASAI3", "MGLU3"]), html)
        self.assertEqual(set(_criadas(updates)), {"MGLU3"})
        self.assertEqual(digest["reconciliacao"]["sem_identidade"],
                         ["ASAI3"])
        self.assertIn("sem_identidade:['ASAI3']", log)

    def test_fallback_cnpj_csna3_raiz55_entram_com_nome_oficial(self):
        # Vínculo FCA por ticker falhou (não estão em identidades),
        # mas `ativos` tem CNPJ válido e o FCA confirma o emissor
        # pelo CNPJ: entram com CNPJ em AJ e nome oficial em AH.
        self.identidades = {}
        self.identidades_por_cnpj = {
            "11222333000181": "Companhia Siderurgica Exemplo",
            "12345678000195": "Raizen Exemplo Energia",
        }
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("CSNA3", *RUIM_ACAO),
                            ("RAIZ55", *RUIM_ACAO)])
        updates, digest, _aba, _registrar, _log = self._rodar_acoes(
            planilha,
            _consulta(["CSNA3", "RAIZ55"],
                      cnpjs={"CSNA3": "11.222.333/0001-81",
                             "RAIZ55": "12345678000195"}),
            html, limite_novatas=100, somente_reconciliacao=True)
        criadas = _criadas(updates)
        self.assertEqual(set(criadas), {"CSNA3", "RAIZ55"})
        celulas = _celulas(updates)
        linha_csna = criadas["CSNA3"][1:]
        linha_raiz = criadas["RAIZ55"][1:]
        self.assertEqual(celulas[f"AJ{linha_csna}"], "11222333000181")
        self.assertEqual(celulas[f"AH{linha_csna}"],
                         "Companhia Siderurgica Exemplo")
        self.assertEqual(celulas[f"AJ{linha_raiz}"], "12345678000195")
        self.assertEqual(celulas[f"AH{linha_raiz}"],
                         "Raizen Exemplo Energia")
        self.assertEqual(digest["reconciliacao"]["sem_identidade"], [])

    def test_fallback_sem_cnpj_ou_invalido_segue_sem_identidade(self):
        self.identidades = {}
        self.identidades_por_cnpj = {
            "11222333000181": "Companhia Siderurgica Exemplo",
        }
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("AAAA3", *RUIM_ACAO),
                            ("BBBB3", *RUIM_ACAO), ("CCCC3", *RUIM_ACAO)])
        updates, digest, _aba, _registrar, _log = self._rodar_acoes(
            planilha,
            _consulta(["AAAA3", "BBBB3", "CCCC3"],
                      cnpjs={"AAAA3": "11111111000111",
                             "CCCC3": "PENDENTE-CCCC3"}),
            html, limite_novatas=100, somente_reconciliacao=True)
        # AAAA3: dígitos verificadores inválidos. BBBB3: sem CNPJ em
        # ativos. CCCC3: marcador pendente. Nenhuma entra chutada.
        self.assertEqual(_criadas(updates), {})
        self.assertEqual(digest["reconciliacao"]["sem_identidade"],
                         ["AAAA3", "BBBB3", "CCCC3"])

    def test_reconcilia_mesmo_sem_fundamentus(self):
        planilha = _Planilha(["PETR4"], [])
        updates, digest, _aba, _registrar, _log = self._rodar_acoes(
            planilha, _consulta(["ASAI3"]), erro_fundamentus=True)
        self.assertEqual(_criadas(updates), {"ASAI3": "A3"})
        self.assertTrue(digest["fundamentus_indisponivel"])
        self.assertIn("reconciliação de órfãs entrou", digest["texto"])

    def test_neon_indisponivel_descoberta_segue_como_hoje(self):
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("AAAA3", *BOA_ACAO)])
        updates, digest, _aba, registrar, _log = self._rodar_acoes(
            planilha, _consulta([], erro="RuntimeError"), html)
        self.assertEqual(set(_criadas(updates)), {"AAAA3"})
        registrar.assert_called_once_with(["AAAA3"], AGORA)
        self.assertEqual(digest["reconciliacao"]["erro"], "RuntimeError")

    def test_idempotencia_segunda_rodada_nao_duplica(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE ativos (ticker TEXT, tipo TEXT)")
            conn.exec_driver_sql(
                "CREATE TABLE mercado_cotacoes_eod"
                " (data_referencia DATE, ticker TEXT, fechamento NUMERIC)")
            conn.exec_driver_sql(
                "INSERT INTO ativos VALUES ('PETR4','ACAO'),('ASAI3','ACAO')")
            conn.exec_driver_sql(
                "INSERT INTO mercado_cotacoes_eod"
                " VALUES ('2026-12-15','ASAI3',5.55)")

        def buscar_real(classe, tickers):
            with Session(engine) as sessao:
                return orfaos_da_planilha(sessao, classe, tickers)

        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO)])
        patches = self._patches_acoes(html)
        patches.append(patch(
            "services.reconciliacao_planilha.buscar_orfaos",
            side_effect=buscar_real))
        mocks = [p.start() for p in patches]
        try:
            mocks[1].return_value.info = {"currentPrice": 10.0}
            with redirect_stdout(io.StringIO()):
                updates, _d, aba = rodar_garimpo_acoes(
                    planilha, AGORA, AGORA_SP, FUSO, sleep=lambda s: None)
                aba.batch_update(updates)
                updates2, digest2, _aba2 = rodar_garimpo_acoes(
                    planilha, AGORA, AGORA_SP, FUSO, sleep=lambda s: None)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(aba.tickers(), ["PETR4", "ASAI3"])
        self.assertEqual(_criadas(updates2), {})
        self.assertEqual(digest2["reconciliacao"]["orfaos"], [])

    def test_somente_reconciliacao_com_limite_elevado(self):
        planilha = _Planilha(["PETR4"], [])
        html = _html_acoes([("PETR4", *BOA_ACAO), ("ASAI3", *RUIM_ACAO),
                            ("MGLU3", *RUIM_ACAO), ("CCCC3", *RUIM_ACAO),
                            ("AAAA3", *BOA_ACAO)])
        updates, _digest, _aba, registrar, _log = self._rodar_acoes(
            planilha, _consulta(["ASAI3", "CCCC3", "MGLU3"]), html,
            limite_novatas=100, somente_reconciliacao=True)
        # Backfill: as 3 órfãs de uma vez; descoberta e linha existente
        # (PETR4, mesmo em oportunidade) não são tocadas.
        self.assertEqual(set(_criadas(updates)),
                         {"ASAI3", "CCCC3", "MGLU3"})
        self.assertFalse(any(u["range"].endswith("2") for u in updates))
        registrar.assert_called_once_with([], AGORA)


class GarimpoFiisReconciliacaoTest(_BaseGarimpo):
    def test_rztr11_entra_sem_oportunidade_com_tipo_do_catalogo(self):
        planilha = _Planilha([], ["MXRF11"])
        html = _html_fiis([("MXRF11", *RUIM_FII), ("RZTR11", *RUIM_FII)])
        updates, digest, _aba, registrar, _log = self._rodar_fiis(
            planilha, _consulta(["RZTR11"]), html)
        celulas = _celulas(updates)
        self.assertEqual(_criadas(updates), {"RZTR11": "A3"})
        # Precedência existente (PR #188): catálogo verificado, sem chute.
        self.assertEqual(celulas["B3"], "Híbrido")
        self.assertEqual(celulas["C3"], "Misto")
        registrar.assert_called_once_with([], AGORA)
        self.assertEqual(digest["reconciliacao"]["selecionadas"],
                         ["RZTR11"])

    def test_teto_compartilhado_e_classificacao_pendente_honesta(self):
        planilha = _Planilha([], ["MXRF11"])
        html = _html_fiis([("MXRF11", *RUIM_FII), ("RZTR11", *RUIM_FII),
                           ("CCCC11", *BOA_FII)])
        updates, _digest, _aba, registrar, _log = self._rodar_fiis(
            planilha, _consulta(["AAAA11", "BBBB11", "RZTR11"]), html)
        criadas = _criadas(updates)
        self.assertEqual(set(criadas), {"AAAA11", "BBBB11", "RZTR11"})
        self.assertNotIn("CCCC11", criadas)
        registrar.assert_called_once_with([], AGORA)
        celulas = _celulas(updates)
        linha_aaaa = criadas["AAAA11"][1:]
        # Sem evidência de classificação: N/D, nunca um Tipo chutado.
        self.assertEqual(celulas[f"B{linha_aaaa}"], "N/D")

    def test_um_reconciliado_descoberta_preenche_vagas(self):
        planilha = _Planilha([], ["MXRF11"])
        html = _html_fiis([("MXRF11", *RUIM_FII), ("RZTR11", *RUIM_FII),
                           ("CCCC11", *BOA_FII), ("DDDD11", *BOA_FII)])
        updates, _digest, _aba, registrar, _log = self._rodar_fiis(
            planilha, _consulta(["RZTR11"]), html)
        criadas = set(_criadas(updates))
        self.assertEqual(criadas, {"RZTR11", "CCCC11", "DDDD11"})
        chamadas = registrar.call_args.args[0]
        self.assertEqual(set(chamadas), {"CCCC11", "DDDD11"})

    def test_reconcilia_mesmo_sem_fundamentus(self):
        planilha = _Planilha([], ["MXRF11"])
        updates, digest, _aba, _registrar, _log = self._rodar_fiis(
            planilha, _consulta(["RZTR11"]), erro_fundamentus=True)
        celulas = _celulas(updates)
        self.assertEqual(_criadas(updates), {"RZTR11": "A3"})
        self.assertEqual(celulas["B3"], "Híbrido")
        self.assertEqual(celulas["C3"], "Misto")
        self.assertTrue(digest["fundamentus_indisponivel"])


class BackfillManualTest(_BaseGarimpo):
    identidades = GarimpoAcoesReconciliacaoTest.identidades

    def test_linhas_criadas_aceita_range_reescrito_pelo_gspread(self):
        from scripts.reconciliar_planilha import _linhas_criadas

        updates = [
            {"range": "A98", "values": [["CSNA3"]]},
            {"range": "'BD_Acoes'!A99", "values": [["RAIZ55"]]},
            {"range": "BD_FIIs!A36", "values": [["RZTR11"]]},
            {"range": "'BD_Acoes'!B98", "values": [["Setor"]]},
            {"range": "'BD_Acoes'!AJ98", "values": [["11222333000181"]]},
        ]
        self.assertEqual(_linhas_criadas(updates), [
            {"ticker": "CSNA3", "linha": 98},
            {"ticker": "RAIZ55", "linha": 99},
            {"ticker": "RZTR11", "linha": 36},
        ])

    def _planilha_e_buscar(self):
        planilha = _Planilha(
            ["PETR4"], ["MXRF11"],
            formulas_acoes=[["Ticker"], ["PETR4", "=SUM(C2:C2)"]],
            formulas_fiis=[["Ticker"], ["MXRF11", "=SUM(D2:D2)"]])
        orfaos_iniciais = {"ACAO": ["ASAI3", "CCCC3", "MGLU3"],
                           "FII": ["RZTR11"]}

        def buscar(classe, tickers):
            presentes = set(tickers)
            return _consulta(
                [t for t in orfaos_iniciais[classe] if t not in presentes],
                sem_cotacao=["BSLI3", "BSLI4"] if classe == "ACAO" else [])

        return planilha, buscar

    def _patches_backfill(self):
        html_acoes = _html_acoes(
            [("PETR4", *RUIM_ACAO), ("ASAI3", *RUIM_ACAO),
             ("CCCC3", *RUIM_ACAO), ("MGLU3", *RUIM_ACAO)])
        html_fiis = _html_fiis([("MXRF11", *RUIM_FII),
                                ("RZTR11", *RUIM_FII)])
        return [
            patch("modules.scraper_acoes.get_request_with_retry",
                  return_value=_resposta(html_acoes)),
            patch("modules.scraper_fiis.get_request_with_retry",
                  return_value=_resposta(html_fiis)),
            patch("modules.scraper_acoes.obter_carteira_popular",
                  return_value=[]),
            patch("modules.scraper_fiis.obter_carteira_popular",
                  return_value=[]),
            patch("modules.scraper_acoes.yf.Ticker"),
            patch("modules.scraper_fiis.yf.Ticker"),
            patch("modules.scraper_acoes._registrar_novatas_no_universo"),
            patch("modules.scraper_fiis._registrar_novatos_fiis_no_universo"),
            patch("services.oportunidades_auditaveis."
                  "registrar_acoes_dataframe"),
            patch("services.capital_yahoo.observar", return_value=None),
            patch("services.taxonomia_fiis_automatica."
                  "_tickers_manualmente_bloqueados", return_value=set()),
            patch("services.identidade_fundamentos_acoes.IdentidadeFCA",
                  self._resolver_fake()),
        ]

    def test_backfill_com_backup_validacao_e_idempotencia(self):
        from scripts.reconciliar_planilha import executar_backfill

        planilha, buscar = self._planilha_e_buscar()
        patches = self._patches_backfill()
        mocks = [p.start() for p in patches]
        try:
            mocks[4].return_value.info = {"currentPrice": 10.0}
            mocks[5].return_value.info = {"currentPrice": 9.87}
            with tempfile.TemporaryDirectory() as tmp:
                caminho = Path(tmp) / "backup.json"
                with patch("services.reconciliacao_planilha.buscar_orfaos",
                           side_effect=buscar), \
                        redirect_stdout(io.StringIO()):
                    resultado = executar_backfill(
                        planilha, caminho, agora_dt=AGORA, buscar=buscar)
                    # Segunda execução: nada novo (idempotente).
                    resultado2 = executar_backfill(
                        planilha, Path(tmp) / "backup2.json",
                        agora_dt=AGORA, buscar=buscar)
                backup = json.loads(caminho.read_text(encoding="utf-8"))
        finally:
            for p in patches:
                p.stop()

        acoes = resultado["classes"]["ACAO"]
        fiis = resultado["classes"]["FII"]
        # As 3 órfãs de uma vez (rodada normal faria 2) + RZTR11.
        self.assertEqual((acoes["antes"], acoes["depois"]), (1, 4))
        self.assertEqual({c["ticker"] for c in acoes["criadas"]},
                         {"ASAI3", "CCCC3", "MGLU3"})
        self.assertEqual(acoes["pendentes"], [])
        self.assertEqual(acoes["sem_cotacao"], ["BSLI3", "BSLI4"])
        self.assertEqual((fiis["antes"], fiis["depois"]), (1, 2))
        self.assertEqual([c["ticker"] for c in fiis["criadas"]], ["RZTR11"])
        self.assertEqual(planilha.abas["BD_Acoes"].tickers(),
                         ["PETR4", "ASAI3", "CCCC3", "MGLU3"])
        self.assertEqual(planilha.abas["BD_FIIs"].tickers(),
                         ["MXRF11", "RZTR11"])
        # Backup prévio com valores E fórmulas, resultado gravado nele.
        self.assertEqual(backup["abas"]["BD_Acoes"]["tickers"], ["PETR4"])
        self.assertEqual(backup["abas"]["BD_Acoes"]["formulas"][1][1],
                         "=SUM(C2:C2)")
        self.assertIn("resultado", backup)
        # Teto diário não conta reconciliadas nem no backfill.
        mocks[6].assert_called_with([], AGORA)
        mocks[7].assert_called_with([], AGORA)
        # Idempotência.
        self.assertEqual(resultado2["classes"]["ACAO"]["criadas"], [])
        self.assertEqual(resultado2["classes"]["FII"]["criadas"], [])

    def test_sem_backup_nada_e_escrito(self):
        from scripts.reconciliar_planilha import executar_backfill

        planilha, buscar = self._planilha_e_buscar()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                # Caminho é um diretório: exportar o backup falha.
                executar_backfill(planilha, Path(tmp), agora_dt=AGORA,
                                  buscar=buscar)
        self.assertEqual(planilha.abas["BD_Acoes"].tickers(), ["PETR4"])
        self.assertEqual(planilha.abas["BD_Acoes"].batch_updates, [])
        self.assertEqual(planilha.abas["BD_FIIs"].batch_updates, [])

    def test_rollback_limpa_so_linhas_criadas_e_confere_ticker(self):
        from scripts.reconciliar_planilha import executar_backfill, rollback

        planilha, buscar = self._planilha_e_buscar()
        patches = self._patches_backfill()
        mocks = [p.start() for p in patches]
        try:
            mocks[4].return_value.info = {"currentPrice": 10.0}
            mocks[5].return_value.info = {"currentPrice": 9.87}
            with tempfile.TemporaryDirectory() as tmp:
                caminho = Path(tmp) / "backup.json"
                with patch("services.reconciliacao_planilha.buscar_orfaos",
                           side_effect=buscar), \
                        redirect_stdout(io.StringIO()):
                    executar_backfill(planilha, caminho, agora_dt=AGORA,
                                      buscar=buscar)
                # Linha criada adulterada depois: rollback não toca nela.
                aba_acoes = planilha.abas["BD_Acoes"]
                linha_mglu = aba_acoes.tickers().index("MGLU3") + 2
                aba_acoes.linhas[linha_mglu - 1][0] = "XXXX3"
                relatorio = rollback(planilha, caminho)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(planilha.abas["BD_Acoes"].tickers(),
                         ["PETR4", "XXXX3"])
        self.assertEqual(planilha.abas["BD_FIIs"].tickers(), ["MXRF11"])
        ignoradas = relatorio["ignoradas"]["BD_Acoes"]
        self.assertEqual([i["ticker"] for i in ignoradas], ["MGLU3"])
        self.assertEqual(ignoradas[0]["ticker_atual"], "XXXX3")

    def test_plano_dry_run_nao_escreve(self):
        from scripts.reconciliar_planilha import plano_reconciliacao

        planilha, buscar = self._planilha_e_buscar()
        plano = plano_reconciliacao(planilha, buscar=buscar)
        self.assertEqual(plano["ACAO"]["orfaos"],
                         ["ASAI3", "CCCC3", "MGLU3"])
        self.assertEqual(plano["FII"]["orfaos"], ["RZTR11"])
        self.assertEqual(planilha.abas["BD_Acoes"].batch_updates, [])
        self.assertEqual(planilha.abas["BD_FIIs"].batch_updates, [])


if __name__ == "__main__":
    unittest.main()

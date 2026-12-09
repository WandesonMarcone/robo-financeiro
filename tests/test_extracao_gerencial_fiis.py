"""Testes da extração gerencial de FIIs (WALT, alavancagem, inquilinos, vacância).

Fixtures baseadas na captura de 07/12/2026 (fii-correcoes/correcoes_fiis.csv):
textos de gerencial simulados com os mesmos valores e trechos literais
encontrados nos relatórios reais. A IA é sempre mockada — nenhum teste
chama provedor real nem escreve em Sheets/Neon de produção.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from services.extracao_gerencial_fiis import (
    AVISO_PAPEL,
    AVISO_SEM_DADO,
    STATUS_CHECAGEM_UNICA,
    STATUS_CONCORDANTE,
    STATUS_DIVERGENTE,
    STATUS_FUNDO_PAPEL,
    TEMPERATURA_EXTRACAO,
    aplicar_aviso_fundo_papel,
    aplicar_extracao_planilha,
    comparar_alavancagem,
    comparar_extracoes,
    eh_fundo_papel,
    extrair_alavancagem_dupla,
    extrair_dados_gerencial_dupla,
    formatar_para_planilha,
    ja_tem_extracao,
    montar_prompt_alavancagem,
    montar_prompt_extracao,
    nome_canonico_inquilino,
    normalizar_nome_inquilino,
    processar_extracao_gerencial,
    registrar_divergencia,
    tipo_fundo_da_planilha,
    validar_extracao,
)

TEXTO_GGRC11 = (
    "Relatório de Gestão GGRC11 outubro de 2026. WAULT 4,47 anos. "
    "TIPOLOGIA 0,49% VACÂNCIA. O fundo possui 18 imóveis logísticos."
)
TEXTO_GARE11 = (
    "Relatório Gerencial GARE11 outubro de 2026. WAULT de 8,7 anos. "
    "VACÂNCIA 0,0% física e financeira. Tabela de locatários: "
    "Grupo Carrefour 41%; BAT 18%; GPA 12% da receita imobiliária."
)
TEXTO_MXRF11 = (
    "Relatório Gerencial MXRF11 outubro de 2026. Fundo imobiliário de papel: "
    "CRIs 73,5% da carteira. Prazo médio da carteira de CRIs de 3,8 anos. "
    "Não há imóveis para locação nem inquilinos diretos."
)
TEXTO_MXRF11_ALAVANCAGEM = (
    "Relatório Gerencial MXRF11 outubro de 2026. Fundo imobiliário de papel: "
    "CRIs 73,5% da carteira. Prazo médio da carteira de CRIs de 3,8 anos. "
    "Alavancagem de 15,2% do patrimônio líquido. "
    "Não há imóveis para locação nem inquilinos diretos."
)
TEXTO_XPML11 = (
    "Relatório Gerencial XPML11 outubro de 2026. O custo médio de ocupação "
    "foi de 12,5%, enquanto a vacância física e a inadimplência líquida "
    "encerraram o período em 5,3% e 2,7%, respectivamente. "
    "O fundo não divulga prazo médio dos contratos."
)
TEXTO_TRXF11 = (
    "Relatório Gerencial TRXF11 outubro de 2026. WALT de 11,01 anos. "
    "Alavancagem líquida de 19,19% do patrimônio líquido. "
    "Vacância física de 0,5% e vacância financeira de 0,3%."
)
# WALT declarado em meses (caso real do teste de 07/12/2026: uma passada
# achava o WALT e a outra não). 53 meses = 4,42 anos.
TEXTO_GGRC11_MESES = (
    "Relatório de Gestão GGRC11 outubro de 2026. Prazo médio ponderado "
    "dos contratos de 53 meses. O fundo possui 18 imóveis logísticos."
)
TEXTO_WALT_ANOS_MESES = (
    "Relatório Gerencial LVBI11 outubro de 2026. Prazo médio de 4 anos "
    "e 6 meses. O fundo possui 10 imóveis logísticos."
)


def _json_ia(**campos):
    base = {
        "walt_anos": None,
        "alavancagem_pct": None,
        "inquilinos": [],
        "vacancia_fisica_pct": None,
        "vacancia_financeira_pct": None,
        "prazo_medio_carteira_cri_anos": None,
        "fundo_papel": False,
        "data_referencia": "2026-10-31",
        "evidencias": [],
        "campos_nao_informados": [],
        "observacao": "",
    }
    base.update(campos)
    return json.dumps(base, ensure_ascii=False)


def _dupla_igual(json_str):
    return mock.Mock(
        return_value=((json_str, "groq", "m1"), (json_str, "openrouter", "m2"))
    )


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


class TestValidacao(unittest.TestCase):
    def test_ggrc11_walt_e_vacancia(self):
        bruto = json.loads(_json_ia(
            walt_anos=4.47, vacancia_fisica_pct=0.49,
            evidencias=[
                {"campo": "walt_anos", "trecho": "WAULT 4,47 anos"},
                {"campo": "vacancia_fisica_pct", "trecho": "TIPOLOGIA 0,49% VACÂNCIA"},
            ],
        ))
        dados, problemas = validar_extracao(bruto, TEXTO_GGRC11)
        self.assertEqual(dados["walt_anos"], 4.47)
        self.assertEqual(dados["vacancia_fisica_pct"], 0.49)
        self.assertEqual(problemas, [])

    def test_trecho_fora_do_texto_invalida_o_campo(self):
        bruto = json.loads(_json_ia(
            walt_anos=9.9,
            evidencias=[{"campo": "walt_anos", "trecho": "WAULT 9,9 anos"}],
        ))
        dados, problemas = validar_extracao(bruto, TEXTO_GGRC11)
        self.assertIsNone(dados["walt_anos"])
        self.assertTrue(any("walt_anos" in p for p in problemas))

    def test_campo_sem_evidencia_vira_null(self):
        bruto = json.loads(_json_ia(walt_anos=4.47, evidencias=[]))
        dados, _ = validar_extracao(bruto, TEXTO_GGRC11)
        self.assertIsNone(dados["walt_anos"])
        self.assertIn("walt_anos", dados["campos_nao_informados"])

    def test_fundo_papel_nao_tem_walt_nem_inquilinos(self):
        bruto = json.loads(_json_ia(
            walt_anos=3.8, fundo_papel=True,
            prazo_medio_carteira_cri_anos=None,
            inquilinos=[{"nome": "Devedor X", "pct_receita": 10.0}],
            evidencias=[
                {"campo": "walt_anos", "trecho": "Prazo médio da carteira de CRIs de 3,8 anos"},
            ],
        ))
        dados, _ = validar_extracao(bruto, TEXTO_MXRF11)
        self.assertIsNone(dados["walt_anos"])
        self.assertEqual(dados["prazo_medio_carteira_cri_anos"], 3.8)
        self.assertEqual(dados["inquilinos"], [])

    def test_soma_inquilinos_acima_de_100_descarta_pct(self):
        bruto = json.loads(_json_ia(
            inquilinos=[
                {"nome": "A", "pct_receita": 80.0},
                {"nome": "B", "pct_receita": 40.0},
            ],
        ))
        dados, problemas = validar_extracao(bruto, "texto qualquer")
        self.assertEqual([i["pct_receita"] for i in dados["inquilinos"]], [None, None])
        self.assertTrue(any("inquilinos" in p for p in problemas))

    def test_numero_pt_br_e_percentual(self):
        bruto = json.loads(_json_ia(
            alavancagem_pct="19,19%",
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem líquida de 19,19% do patrimônio líquido"}],
        ))
        dados, problemas = validar_extracao(bruto, TEXTO_TRXF11)
        self.assertEqual(dados["alavancagem_pct"], 19.19)
        self.assertEqual(problemas, [])


class TestDuplaChecagem(unittest.TestCase):
    def test_dupla_concordante_gare11(self):
        payload = _json_ia(
            walt_anos=8.7, vacancia_fisica_pct=0.0, vacancia_financeira_pct=0.0,
            inquilinos=[
                {"nome": "Grupo Carrefour", "pct_receita": 41.0},
                {"nome": "BAT", "pct_receita": 18.0},
                {"nome": "GPA", "pct_receita": 12.0},
            ],
            evidencias=[
                {"campo": "walt_anos", "trecho": "WAULT de 8,7 anos"},
                {"campo": "vacancia_fisica_pct", "trecho": "VACÂNCIA 0,0% física e financeira"},
            ],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)
        ):
            dados, metadados = extrair_dados_gerencial_dupla(TEXTO_GARE11, "GARE11")
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        self.assertEqual(dados["walt_anos"], 8.7)
        # O nome gravado é a forma canônica ("Grupo Carrefour" -> "Carrefour").
        self.assertEqual(dados["inquilinos"][0], {"nome": "Carrefour", "pct_receita": 41.0})

    def test_divergencia_nao_grava(self):
        payload_a = _json_ia(
            walt_anos=3.6,
            evidencias=[{"campo": "walt_anos", "trecho": "WALE 3,6 anos"}],
        )
        payload_b = _json_ia(
            walt_anos=3.7,
            evidencias=[{"campo": "walt_anos", "trecho": "WALE 3,7 anos"}],
        )
        texto = "Relatório LVBI11. WALE 3,6 anos. WALE 3,7 anos segundo outra fonte."
        dupla = mock.Mock(return_value=((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2")))
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            dados, metadados = extrair_dados_gerencial_dupla(texto, "LVBI11")
        self.assertEqual(metadados["status"], STATUS_DIVERGENTE)
        self.assertTrue(any("walt_anos" in d for d in metadados["divergencias"]))

    def test_comparar_tolerancia(self):
        a = {"walt_anos": 4.47, "alavancagem_pct": None, "inquilinos": [],
             "vacancia_fisica_pct": 0.49, "vacancia_financeira_pct": None,
             "prazo_medio_carteira_cri_anos": None, "fundo_papel": False,
             "data_referencia": "2026-10-31"}
        b = dict(a, walt_anos=4.5, vacancia_fisica_pct=0.6)
        acordo, _ = comparar_extracoes(a, b)
        self.assertTrue(acordo)
        acordo, divergencias = comparar_extracoes(a, dict(a, walt_anos=5.0))
        self.assertFalse(acordo)
        self.assertTrue(any("walt_anos" in d for d in divergencias))

    def test_prompt_alavancagem_nao_pede_walt_inquilinos_vacancia(self):
        prompt = montar_prompt_alavancagem("MXRF11", TEXTO_MXRF11_ALAVANCAGEM)
        self.assertIn('"alavancagem_pct"', prompt)
        # O prompt pode CITAR os campos para dizer que NÃO devem ser
        # extraídos; o que não pode é pedi-los como campos do JSON.
        for proibido in ('"walt_anos"', '"inquilinos"', '"vacancia_fisica_pct"',
                         '"vacancia_financeira_pct"'):
            self.assertNotIn(proibido, prompt)

    def test_alavancagem_dupla_concordante(self):
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ):
            dados, metadados = extrair_alavancagem_dupla(TEXTO_MXRF11_ALAVANCAGEM, "MXRF11")
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        self.assertEqual(dados["alavancagem_pct"], 15.2)

    def test_alavancagem_dupla_divergente(self):
        payload_a = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        payload_b = _json_alavancagem(
            alavancagem_pct=16.5,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 16,5% do patrimônio líquido"}],
        )
        dupla = mock.Mock(return_value=((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2")))
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            dados, metadados = extrair_alavancagem_dupla(
                TEXTO_MXRF11_ALAVANCAGEM + " Alavancagem de 16,5% do patrimônio líquido.",
                "MXRF11",
            )
        self.assertEqual(metadados["status"], STATUS_DIVERGENTE)
        self.assertTrue(any("alavancagem_pct" in d for d in metadados["divergencias"]))

    def test_comparar_alavancagem_tolerancia(self):
        a = {"alavancagem_pct": 15.2, "data_referencia": "2026-10-31"}
        b = {"alavancagem_pct": 15.5, "data_referencia": "2026-10-31"}
        acordo, _ = comparar_alavancagem(a, b)
        self.assertTrue(acordo)
        acordo, divergencias = comparar_alavancagem(a, {"alavancagem_pct": 16.5, "data_referencia": "2026-10-31"})
        self.assertFalse(acordo)
        self.assertTrue(any("alavancagem_pct" in d for d in divergencias))


class FakeCelula:
    def __init__(self, value):
        self.value = value


class FakeAba:
    def __init__(self, tickers, valores):
        self._tickers = tickers
        self._valores = dict(valores)  # (linha, col) -> valor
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


class TestNormalizacaoInquilinos(unittest.TestCase):
    def test_normalizar_nome_inquilino(self):
        casos = {
            "Grupo Carrefour": "carrefour",
            "carrefour": "carrefour",
            "CARREFOUR": "carrefour",
            "Grupo  Carrefour  S.A.": "carrefour",
            "Carrefour S/A": "carrefour",
            "Carrefour Ltda": "carrefour",
            "GPA": "gpa",
            "Assaí": "assai",
            "Grupo Pão de Açúcar Ltda": "pao de acucar",
            "  BAT  ": "bat",
        }
        for bruto, esperado in casos.items():
            with self.subTest(bruto=bruto):
                self.assertEqual(normalizar_nome_inquilino(bruto), esperado)

    def test_nome_canonico_inquilino(self):
        casos = {
            "Grupo Carrefour": "Carrefour",
            "carrefour": "Carrefour",
            "CARREFOUR": "Carrefour",
            "Grupo Carrefour S.A.": "Carrefour",
            "GPA": "GPA",
            "BAT": "BAT",
            "Grupo Pão de Açúcar": "Pão de Açúcar",
            "Assaí": "Assaí",
        }
        for bruto, esperado in casos.items():
            with self.subTest(bruto=bruto):
                self.assertEqual(nome_canonico_inquilino(bruto), esperado)

    def test_variacao_de_escrita_concorda_e_grava_canonico(self):
        # O caso do teste prático de 07/12/2026: uma passada diz
        # "Grupo Carrefour", a outra "carrefour" — agora concordam e o
        # nome gravado é a forma canônica "Carrefour".
        payload_a = _json_ia(
            walt_anos=8.7, vacancia_fisica_pct=0.0, vacancia_financeira_pct=0.0,
            inquilinos=[
                {"nome": "Grupo Carrefour", "pct_receita": 41.0},
                {"nome": "BAT", "pct_receita": 18.0},
            ],
            evidencias=[{"campo": "walt_anos", "trecho": "WAULT de 8,7 anos"}],
        )
        payload_b = _json_ia(
            walt_anos=8.7, vacancia_fisica_pct=0.0, vacancia_financeira_pct=0.0,
            inquilinos=[
                {"nome": "carrefour", "pct_receita": 41.0},
                {"nome": "BAT S.A.", "pct_receita": 18.0},
            ],
            evidencias=[{"campo": "walt_anos", "trecho": "WAULT de 8,7 anos"}],
        )
        dupla = mock.Mock(return_value=((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2")))
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            dados, metadados = extrair_dados_gerencial_dupla(TEXTO_GARE11, "GARE11")
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        self.assertEqual(
            dados["inquilinos"],
            [{"nome": "Carrefour", "pct_receita": 41.0},
             {"nome": "BAT", "pct_receita": 18.0}],
        )

    def test_inquilinos_realmente_diferentes_divergem(self):
        base = {"walt_anos": 8.7, "alavancagem_pct": None,
                "inquilinos": [{"nome": "Carrefour", "pct_receita": 41.0}],
                "vacancia_fisica_pct": 0.0, "vacancia_financeira_pct": 0.0,
                "prazo_medio_carteira_cri_anos": None, "fundo_papel": False,
                "data_referencia": "2026-10-31"}
        outro_nome = dict(base, inquilinos=[{"nome": "Assaí", "pct_receita": 41.0}])
        acordo, divergencias = comparar_extracoes(base, outro_nome)
        self.assertFalse(acordo)
        self.assertTrue(any("inquilinos" in d for d in divergencias))
        # Mesmo inquilino, % bem diferente: continua divergindo, e a
        # mensagem usa o nome canônico com os dois valores.
        outro_pct = dict(base, inquilinos=[{"nome": "carrefour", "pct_receita": 30.0}])
        acordo, divergencias = comparar_extracoes(base, outro_pct)
        self.assertFalse(acordo)
        self.assertTrue(any("inquilinos[Carrefour]" in d for d in divergencias))
        self.assertTrue(any("41.0" in d and "30.0" in d for d in divergencias))


class TestDivergenciaVisivel(unittest.TestCase):
    def _dupla_divergente_walt(self):
        payload_a = _json_ia(walt_anos=4.47, evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,47 anos"}])
        payload_b = _json_ia(walt_anos=4.9, evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,9 anos"}])
        return mock.Mock(return_value=((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2")))

    def test_divergencia_emite_detalhes_no_log_e_no_bd_logs(self):
        planilha = FakePlanilha(["GGRC11"], {})
        saida = io.StringIO()
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", self._dupla_divergente_walt()), \
                redirect_stdout(saida):
            resultado = processar_extracao_gerencial(
                "GGRC11", TEXTO_GGRC11 + " WAULT 4,9 anos.", "123",
                "Relatório Gerencial", planilha=planilha, session_factory=None,
            )
        self.assertEqual(resultado["status"], STATUS_DIVERGENTE)
        texto = saida.getvalue()
        self.assertIn("GGRC11", texto)
        self.assertIn("walt_anos", texto)
        self.assertIn("4.47", texto)
        self.assertIn("4.9", texto)
        # BD_Logs recebeu o registro (FakeAba.logs via append_row).
        logs = " ".join(str(linha) for linha in planilha._aba.logs)
        self.assertIn("Divergência", logs)
        self.assertIn("walt_anos", logs)
        # Nada foi escrito em BD_FIIs.
        self.assertEqual(planilha._aba.updates, [])

    def test_divergencia_escreve_github_step_summary(self):
        planilha = FakePlanilha(["GGRC11"], {})
        with tempfile.TemporaryDirectory() as tmp:
            caminho = os.path.join(tmp, "summary.md")
            with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": caminho}), \
                    mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", self._dupla_divergente_walt()):
                resultado = processar_extracao_gerencial(
                    "GGRC11", TEXTO_GGRC11 + " WAULT 4,9 anos.", "123",
                    "Relatório Gerencial", planilha=planilha, session_factory=None,
                )
            self.assertEqual(resultado["status"], STATUS_DIVERGENTE)
            with open(caminho, encoding="utf-8") as arquivo:
                conteudo = arquivo.read()
        self.assertIn("GGRC11", conteudo)
        self.assertIn("walt_anos", conteudo)
        self.assertIn("4.47", conteudo)

    def test_registrar_divergencia_sem_planilha_nem_summary_nao_quebra(self):
        saida = io.StringIO()
        with redirect_stdout(saida):
            texto = registrar_divergencia("GGRC11", ["walt_anos: 4.47 vs 4.9"])
        self.assertIn("GGRC11", texto)
        self.assertIn("walt_anos: 4.47 vs 4.9", saida.getvalue())


class TestFormatacaoEPlanilha(unittest.TestCase):
    def test_formatar_ggrc11(self):
        valores = formatar_para_planilha(
            {"walt_anos": 4.47, "alavancagem_pct": None, "inquilinos": [],
             "vacancia_fisica_pct": 0.49, "fundo_papel": False}
        )
        self.assertEqual(valores, {"K": "4,47 anos", "L": "Não informado no gerencial",
                                   "J": "Não informado no gerencial", "H": "0,49%"})

    def test_formatar_papel(self):
        valores = formatar_para_planilha(
            {"walt_anos": None, "alavancagem_pct": None, "inquilinos": [],
             "vacancia_fisica_pct": None, "fundo_papel": True}
        )
        self.assertEqual(valores["K"], "N/A — fundo de papel")
        self.assertEqual(valores["J"], "N/A — fundo de papel")
        self.assertEqual(valores["L"], "Não informado no gerencial")
        self.assertIsNone(valores["H"])

    def test_formatar_papel_com_alavancagem(self):
        valores = formatar_para_planilha(
            {"walt_anos": None, "alavancagem_pct": 15.2, "inquilinos": [],
             "vacancia_fisica_pct": None, "fundo_papel": True}
        )
        self.assertEqual(valores["K"], "N/A — fundo de papel")
        self.assertEqual(valores["J"], "N/A — fundo de papel")
        self.assertEqual(valores["L"], "15,2%")
        self.assertIsNone(valores["H"])

    def test_aplicar_preserva_valor_por_ausencia(self):
        planilha = FakePlanilha(
            ["GGRC11"], {(2, 11): "4,47 anos", (2, 12): "Pendente de IA", (2, 10): "Não informado / Não aplicável"}
        )
        resultado = aplicar_extracao_planilha(
            planilha, "GGRC11",
            {"walt_anos": None, "alavancagem_pct": None, "inquilinos": [], "fundo_papel": False},
        )
        # K já tinha valor válido: não é sobrescrito pelo aviso.
        self.assertNotIn("K", resultado["gravados"])
        # L estava pendente: recebe o aviso.
        self.assertEqual(resultado["gravados"]["L"], "Não informado no gerencial")
        self.assertEqual(planilha._aba._valores[(2, 11)], "4,47 anos")

    def test_aplicar_vacancia_so_com_flag(self):
        planilha = FakePlanilha(["XPML11"], {(2, 8): "91,80%"})
        extracao = {"walt_anos": None, "alavancagem_pct": 11.9, "inquilinos": [],
                    "vacancia_fisica_pct": 5.3, "fundo_papel": False}
        sem_flag = aplicar_extracao_planilha(planilha, "XPML11", extracao, atualizar_vacancia=False)
        self.assertNotIn("H", sem_flag["gravados"])
        com_flag = aplicar_extracao_planilha(planilha, "XPML11", extracao, atualizar_vacancia=True)
        self.assertEqual(com_flag["gravados"]["H"], "5,3%")


class TestTravaFundoPapel(unittest.TestCase):
    def test_eh_fundo_papel_tipos(self):
        for tipo in (
            "Papel", "PAPEL", "papel/cri", "Papel / CRI", "CRI",
            "Títulos e Valores Mobiliários", "Títulos e Valores Mobiliários ",
            "Fundo de Papel", "papel cri",
        ):
            with self.subTest(tipo=tipo):
                self.assertTrue(eh_fundo_papel(tipo), tipo)
        for tipo in (
            "Tijolo", "Logística", "Papel/Tijolo", "Misto", "Híbrido",
            "Shopping", "Recebíveis", None, "", "  ",
        ):
            with self.subTest(tipo=tipo):
                self.assertFalse(eh_fundo_papel(tipo), tipo)

    def test_eh_fundo_papel_segmentos(self):
        self.assertTrue(eh_fundo_papel(["Papel"]))
        self.assertTrue(eh_fundo_papel(["Títulos e Valores Mobiliários"]))
        self.assertTrue(eh_fundo_papel(["Papel", "CRI"]))
        self.assertFalse(eh_fundo_papel(["Papel", "Tijolo"]))
        self.assertFalse(eh_fundo_papel(["Logística"]))
        self.assertFalse(eh_fundo_papel([]))

    def test_papel_extracao_parcial_so_alavancagem(self):
        # Trava POR CAMPO: WALT/inquilinos/vacância são pulados sem IA e
        # só a alavancagem é extraída, com prompt reduzido. O mock falha
        # se o prompt pedir qualquer outro campo.
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 11): "Pendente de IA", (2, 10): "Pendente de IA",
             (2, 12): "Pendente de IA"},
        )
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ) as dupla:
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11_ALAVANCAGEM, "555", "Relatório Gerencial",
                planilha=planilha,
                session_factory=None,
                tipo_fundo="Papel",
            )
        dupla.assert_called_once()
        self.assertEqual(resultado["status"], STATUS_FUNDO_PAPEL)
        self.assertTrue(resultado["extracao"]["fundo_papel"])
        self.assertTrue(resultado["extracao"]["extracao_parcial_papel"])
        self.assertEqual(resultado["extracao"]["alavancagem_pct"], 15.2)
        # Campos que não se aplicam: null, sem nunca passar pela IA.
        self.assertIsNone(resultado["extracao"]["walt_anos"])
        self.assertEqual(resultado["extracao"]["inquilinos"], [])
        self.assertIsNone(resultado["extracao"]["vacancia_fisica_pct"])
        self.assertIsNone(resultado["extracao"]["vacancia_financeira_pct"])
        self.assertEqual(resultado["planilha"]["gravados"]["K"], AVISO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["J"], AVISO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["L"], "15,2%")

    def test_papel_sem_alavancagem_no_gerencial(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 11): "Pendente de IA", (2, 10): "Pendente de IA",
             (2, 12): "Pendente de IA"},
        )
        payload = _json_alavancagem(
            alavancagem_pct=None, campos_nao_informados=["alavancagem_pct"],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ):
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11, "555", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo="Papel",
            )
        self.assertEqual(resultado["status"], STATUS_FUNDO_PAPEL)
        self.assertIsNone(resultado["extracao"]["alavancagem_pct"])
        self.assertEqual(resultado["planilha"]["gravados"]["K"], AVISO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["J"], AVISO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["L"], AVISO_SEM_DADO)

    def test_papel_divergencia_nao_grava(self):
        payload_a = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        payload_b = _json_alavancagem(
            alavancagem_pct=16.5,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 16,5% do patrimônio líquido"}],
        )

        def _chamar(prompt, **kwargs):
            assert "walt_anos" not in prompt
            return ((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2"))

        planilha = FakePlanilha(["MXRF11"], {(2, 11): "Pendente de IA"})
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia",
            mock.Mock(side_effect=_chamar),
        ):
            resultado = processar_extracao_gerencial(
                "MXRF11",
                TEXTO_MXRF11_ALAVANCAGEM + " Alavancagem de 16,5% do patrimônio líquido.",
                "555", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo="Papel",
            )
        self.assertEqual(resultado["status"], STATUS_DIVERGENTE)
        self.assertEqual(planilha._aba.updates, [])

    def test_papel_checagem_unica_nao_grava(self):
        from modules.module_ia import IAIndisponivelError

        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        planilha = FakePlanilha(["MXRF11"], {(2, 11): "Pendente de IA"})
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia",
            mock.Mock(side_effect=IAIndisponivelError("só um provedor")),
        ), mock.patch(
            "modules.module_ia.analisar_fatos_com_ia",
            mock.Mock(return_value=payload),
        ):
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11_ALAVANCAGEM, "555", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo="Papel",
            )
        self.assertEqual(resultado["status"], STATUS_CHECAGEM_UNICA)
        self.assertEqual(resultado["extracao"]["alavancagem_pct"], 15.2)
        self.assertEqual(planilha._aba.updates, [])

    def test_papel_nao_sobrescreve_valor_valido(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 11): "4,47 anos", (2, 10): "Empresa X 10%",
             (2, 12): "Pendente de IA"},
        )
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ):
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11_ALAVANCAGEM, "555", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo="Papel",
            )
        self.assertEqual(resultado["status"], STATUS_FUNDO_PAPEL)
        # K e J com valor válido não são sobrescritos pelo aviso.
        self.assertNotIn("K", resultado["planilha"]["gravados"])
        self.assertNotIn("J", resultado["planilha"]["gravados"])
        # L pendente recebe a alavancagem extraída.
        self.assertEqual(resultado["planilha"]["gravados"]["L"], "15,2%")
        self.assertEqual(planilha._aba._valores[(2, 11)], "4,47 anos")
        self.assertEqual(planilha._aba._valores[(2, 10)], "Empresa X 10%")

    def test_tipo_resolvido_da_planilha_usa_prompt_reduzido(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 2): "Papel", (2, 11): "Pendente de IA", (2, 10): "Pendente de IA",
             (2, 12): "Pendente de IA"},
        )
        self.assertEqual(tipo_fundo_da_planilha(planilha, "MXRF11"), "Papel")
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ) as dupla:
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11_ALAVANCAGEM, "555", "Relatório Gerencial",
                planilha=planilha, session_factory=None,
            )
        dupla.assert_called_once()
        self.assertEqual(resultado["status"], STATUS_FUNDO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["K"], AVISO_PAPEL)
        self.assertEqual(resultado["planilha"]["gravados"]["L"], "15,2%")

    def test_tijolo_extrai_normalmente(self):
        payload = _json_ia(
            walt_anos=11.01,
            evidencias=[{"campo": "walt_anos", "trecho": "WALT de 11,01 anos"}],
        )
        planilha = FakePlanilha(["TRXF11"], {(2, 11): "Pendente de IA"})
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)):
            resultado = processar_extracao_gerencial(
                "TRXF11", TEXTO_TRXF11, "777", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo="Tijolo",
            )
        self.assertEqual(resultado["status"], STATUS_CONCORDANTE)
        self.assertEqual(resultado["planilha"]["gravados"]["K"], "11,01 anos")

    def test_tipo_desconhecido_extrai_normalmente(self):
        payload = _json_ia(
            walt_anos=11.01,
            evidencias=[{"campo": "walt_anos", "trecho": "WALT de 11,01 anos"}],
        )
        planilha = FakePlanilha(["TRXF11"], {(2, 11): "Pendente de IA"})
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)) as dupla:
            resultado = processar_extracao_gerencial(
                "TRXF11", TEXTO_TRXF11, "777", "Relatório Gerencial",
                planilha=planilha, session_factory=None, tipo_fundo=None,
            )
        dupla.assert_called()
        self.assertEqual(resultado["status"], STATUS_CONCORDANTE)

    def test_segmentos_mistos_nao_sao_papel(self):
        payload = _json_ia(
            walt_anos=11.01,
            evidencias=[{"campo": "walt_anos", "trecho": "WALT de 11,01 anos"}],
        )
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)) as dupla:
            resultado = processar_extracao_gerencial(
                "TRXF11", TEXTO_TRXF11, "777", "Relatório Gerencial",
                planilha=None, session_factory=None,
                tipo_fundo=["Papel", "Tijolo"],
            )
        dupla.assert_called()
        self.assertEqual(resultado["status"], STATUS_CONCORDANTE)

    def test_fundo_papel_ja_processado_nao_reextrai(self):
        resumo = {"extracao_gerencial_dados": {"documento_id_b3": "555", "status": "FUNDO_PAPEL"}}
        self.assertTrue(ja_tem_extracao(resumo, "555"))
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia") as dupla:
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11, "555", "Relatório Gerencial",
                resumo_ia_existente=resumo, tipo_fundo="Papel",
            )
        dupla.assert_not_called()
        self.assertEqual(resultado["status"], "JA_PROCESSADO")

    def test_aplicar_aviso_so_onde_esta_pendente(self):
        planilha = FakePlanilha(
            ["MXRF11"],
            {(2, 11): "Pendente de IA", (2, 10): "Não informado / Não aplicável"},
        )
        resultado = aplicar_aviso_fundo_papel(planilha, "MXRF11")
        self.assertEqual(resultado["gravados"], {"K": AVISO_PAPEL})
        self.assertEqual(planilha._aba._valores[(2, 10)], "Não informado / Não aplicável")


class TestOrquestracao(unittest.TestCase):
    def test_documento_ja_processado_nao_reextrai(self):
        resumo = {"extracao_gerencial_dados": {"documento_id_b3": "999", "status": "CONCORDANTE"}}
        self.assertTrue(ja_tem_extracao(resumo, "999"))
        self.assertFalse(ja_tem_extracao(resumo, "1000"))
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia") as dupla:
            resultado = processar_extracao_gerencial(
                "GGRC11", TEXTO_GGRC11, "999", "Relatório Gerencial",
                resumo_ia_existente=resumo,
            )
        dupla.assert_not_called()
        self.assertEqual(resultado["status"], "JA_PROCESSADO")

    def test_divergencia_nao_escreve_planilha_nem_neon(self):
        payload_a = _json_ia(walt_anos=4.47, evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,47 anos"}])
        payload_b = _json_ia(walt_anos=4.9, evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,9 anos"}])
        dupla = mock.Mock(return_value=((payload_a, "groq", "m1"), (payload_b, "openrouter", "m2")))
        planilha = FakePlanilha(["GGRC11"], {})
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", dupla):
            resultado = processar_extracao_gerencial(
                "GGRC11", TEXTO_GGRC11 + " WAULT 4,9 anos.", "123",
                "Relatório Gerencial", planilha=planilha,
                session_factory=mock.Mock(side_effect=AssertionError("neon não deve ser chamado")),
            )
        self.assertEqual(resultado["status"], STATUS_DIVERGENTE)
        self.assertEqual(planilha._aba.updates, [])

    def test_concordante_grava_planilha(self):
        payload = _json_ia(
            walt_anos=11.01, alavancagem_pct=19.19,
            vacancia_fisica_pct=0.5, vacancia_financeira_pct=0.3,
            evidencias=[
                {"campo": "walt_anos", "trecho": "WALT de 11,01 anos"},
                {"campo": "alavancagem_pct", "trecho": "Alavancagem líquida de 19,19% do patrimônio líquido"},
                {"campo": "vacancia_fisica_pct", "trecho": "Vacância física de 0,5% e vacância financeira de 0,3%"},
            ],
        )
        planilha = FakePlanilha(["TRXF11"], {(2, 11): "Pendente de IA", (2, 12): "Pendente de IA", (2, 10): "Não informado / Não aplicável", (2, 8): "0,00%"})
        with mock.patch("modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)):
            resultado = processar_extracao_gerencial(
                "TRXF11", TEXTO_TRXF11, "777", "Relatório Gerencial",
                planilha=planilha, session_factory=None,
            )
        self.assertEqual(resultado["status"], STATUS_CONCORDANTE)
        self.assertEqual(resultado["planilha"]["gravados"]["K"], "11,01 anos")
        self.assertEqual(resultado["planilha"]["gravados"]["L"], "19,19%")
        # Neon sem DATABASE_URL falha de forma isolada, sem derrubar o resto.
        self.assertIn("neon", [p.split(":")[0] for p in resultado["problemas"]])


class TestNeon(unittest.TestCase):
    def test_persistir_atualiza_somente_linha_mais_recente(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker

        from pipeline_dados.modelos_snapshots import BaseSnapshots
        from pipeline_dados.repositorio_snapshots import persistir_extracao_gerencial_fii

        engine = create_engine("sqlite:///:memory:")
        BaseSnapshots.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker VARCHAR(10), cnpj VARCHAR(20))"
            ))
            conn.execute(text("INSERT INTO ativos (id, ticker, cnpj) VALUES (1, 'GGRC11', '00000000000000')"))
            conn.execute(text(
                "INSERT INTO snapshots_fiis (id, ativo_id, data_referencia, data_coleta, walt, alavancagem) "
                "VALUES (1, 1, '2026-12-03', '2026-12-03 10:00:00', '4,0 anos', '10%'), "
                "(2, 1, '2026-12-04', '2026-12-04 10:00:00', NULL, NULL)"
            ))
        fabrica = sessionmaker(bind=engine)
        resultado = persistir_extracao_gerencial_fii(
            "GGRC11", walt="4,47 anos", alavancagem=None,
            fonte="Relatório gerencial", url_origem="https://exemplo.test/ggrc",
            session_factory=fabrica,
        )
        self.assertTrue(resultado["atualizado"])
        self.assertEqual(resultado["data_referencia"], "2026-12-04")
        with engine.connect() as conn:
            linhas = conn.execute(text(
                "SELECT data_referencia, walt, alavancagem FROM snapshots_fiis ORDER BY data_referencia"
            )).fetchall()
        self.assertEqual(linhas[0][1], "4,0 anos")  # linha antiga intacta
        self.assertEqual(linhas[0][2], "10%")
        self.assertEqual(linhas[1][1], "4,47 anos")
        self.assertIsNone(linhas[1][2])  # ausência não apaga valor válido

    def test_persistir_sem_snapshot_nao_inventa_linha(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker

        from pipeline_dados.modelos_snapshots import BaseSnapshots
        from pipeline_dados.repositorio_snapshots import persistir_extracao_gerencial_fii

        engine = create_engine("sqlite:///:memory:")
        BaseSnapshots.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker VARCHAR(10), cnpj VARCHAR(20))"
            ))
            conn.execute(text("INSERT INTO ativos (id, ticker, cnpj) VALUES (1, 'KNCR11', '00000000000000')"))
        fabrica = sessionmaker(bind=engine)
        resultado = persistir_extracao_gerencial_fii("KNCR11", walt="1 ano", session_factory=fabrica)
        self.assertFalse(resultado["atualizado"])

    def test_papel_alavancagem_vai_para_neon_sem_walt(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker

        from pipeline_dados.modelos_snapshots import BaseSnapshots
        from pipeline_dados.repositorio_snapshots import persistir_extracao_gerencial_fii

        engine = create_engine("sqlite:///:memory:")
        BaseSnapshots.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE ativos (id INTEGER PRIMARY KEY, ticker VARCHAR(10), cnpj VARCHAR(20))"
            ))
            conn.execute(text("INSERT INTO ativos (id, ticker, cnpj) VALUES (1, 'MXRF11', '00000000000000')"))
            conn.execute(text(
                "INSERT INTO snapshots_fiis (id, ativo_id, data_referencia, data_coleta, walt, alavancagem) "
                "VALUES (1, 1, '2026-12-03', '2026-12-03 10:00:00', '4,0 anos', '10%'), "
                "(2, 1, '2026-12-04', '2026-12-04 10:00:00', NULL, NULL)"
            ))
        fabrica = sessionmaker(bind=engine)
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ):
            resultado = processar_extracao_gerencial(
                "MXRF11", TEXTO_MXRF11_ALAVANCAGEM, "555", "Relatório Gerencial",
                planilha=None, session_factory=fabrica, tipo_fundo="Papel",
            )
        self.assertEqual(resultado["status"], STATUS_FUNDO_PAPEL)
        self.assertTrue(resultado["neon"]["atualizado"])
        self.assertEqual(resultado["neon"]["alavancagem"], "15,2%")
        self.assertIsNone(resultado["neon"]["walt"])
        with engine.connect() as conn:
            linhas = conn.execute(text(
                "SELECT data_referencia, walt, alavancagem FROM snapshots_fiis ORDER BY data_referencia"
            )).fetchall()
        self.assertEqual(linhas[0][1], "4,0 anos")  # linha antiga intacta
        self.assertEqual(linhas[0][2], "10%")
        self.assertIsNone(linhas[1][1])  # WALT de papel continua null
        self.assertEqual(linhas[1][2], "15,2%")


class TestEstabilidadeExtracao(unittest.TestCase):
    """Item 3: as 3 divergências do teste de 07/12/2026 (GGRC11, TRXF11,
    GARE11) vieram de instabilidade da extração, não de normalização.

    - GGRC11: WALT 4,47 vs vazio (uma passada não achou o WALT).
    - TRXF11: WALT 11,01 vs vazio + inquilinos lidos de gráficos.
    - GARE11: fundo de tijolo classificado como papel numa passada.
    """

    def test_prompt_guia_busca_do_walt_e_conversao_de_meses(self):
        prompt = montar_prompt_extracao("GGRC11", TEXTO_GGRC11_MESES)
        for trecho in (
            "WAULT",
            "WALE",
            "prazo médio (ponderado) dos contratos",
            "53 meses",
            "divida por 12",
            "4,42 anos",
            "não calcule a média por conta própria",
        ):
            with self.subTest(trecho=trecho):
                self.assertIn(trecho, prompt)

    def test_prompt_so_aceita_inquilinos_de_lista_textual(self):
        prompt = montar_prompt_extracao("TRXF11", TEXTO_TRXF11)
        self.assertIn("lista TEXTUAL de locatários", prompt)
        self.assertIn("NÃO entram na lista", prompt)
        self.assertIn("gráfico", prompt)

    def test_prompt_traz_criterio_explicito_de_fundo_papel(self):
        prompt = montar_prompt_extracao("GARE11", TEXTO_GARE11)
        self.assertIn("fundo_papel = true SOMENTE", prompt)
        self.assertIn("imóveis próprios", prompt)
        self.assertIn("Em dúvida,", prompt)
        self.assertIn("fundo_papel = false", prompt)

    def test_extracao_dupla_usa_temperatura_zero(self):
        self.assertEqual(TEMPERATURA_EXTRACAO, 0.0)
        payload = _json_ia(
            walt_anos=4.47,
            evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,47 anos"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)
        ) as dupla:
            dados, metadados = extrair_dados_gerencial_dupla(TEXTO_GGRC11, "GGRC11")
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        dupla.assert_called_once()
        self.assertEqual(dupla.call_args.kwargs["temperature"], 0.0)

    def test_alavancagem_dupla_usa_temperatura_zero(self):
        payload = _json_alavancagem(
            alavancagem_pct=15.2,
            evidencias=[{"campo": "alavancagem_pct", "trecho": "Alavancagem de 15,2% do patrimônio líquido"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_reduzida(payload)
        ) as dupla:
            dados, metadados = extrair_alavancagem_dupla(
                TEXTO_MXRF11_ALAVANCAGEM, "MXRF11"
            )
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        dupla.assert_called_once()
        self.assertEqual(dupla.call_args.kwargs["temperature"], 0.0)

    def test_extracao_unica_tambem_usa_temperatura_zero(self):
        from services.extracao_gerencial_fiis import extrair_dados_gerencial

        payload = _json_ia(
            walt_anos=4.47,
            evidencias=[{"campo": "walt_anos", "trecho": "WAULT 4,47 anos"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_ia",
            mock.Mock(return_value=payload),
        ) as unica:
            dados = extrair_dados_gerencial(TEXTO_GGRC11, "GGRC11")
        self.assertEqual(dados["walt_anos"], 4.47)
        unica.assert_called_once()
        self.assertEqual(unica.call_args.kwargs["temperature"], 0.0)

    def test_dupla_ia_repassa_temperatura_as_duas_passadas(self):
        from modules.module_ia import analisar_fatos_com_dupla_ia

        respostas = [("{}", "groq", "m1"), ("{}", "openrouter", "m2")]
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_ia",
            mock.Mock(side_effect=respostas),
        ) as unica:
            primeira, segunda = analisar_fatos_com_dupla_ia(
                "prompt", temperature=0.0
            )
        self.assertEqual(primeira, ("{}", "groq", "m1"))
        self.assertEqual(segunda, ("{}", "openrouter", "m2"))
        self.assertEqual(unica.call_count, 2)
        for chamada in unica.call_args_list:
            self.assertEqual(chamada.kwargs["temperature"], 0.0)

    def test_dupla_ia_mantem_temperatura_padrao_quando_nao_informada(self):
        from modules.module_ia import analisar_fatos_com_dupla_ia

        respostas = [("{}", "groq", "m1"), ("{}", "openrouter", "m2")]
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_ia",
            mock.Mock(side_effect=respostas),
        ) as unica:
            analisar_fatos_com_dupla_ia("prompt")
        self.assertEqual(unica.call_count, 2)
        for chamada in unica.call_args_list:
            self.assertEqual(chamada.kwargs["temperature"], 0.1)

    def test_walt_em_meses_com_evidencia_e_aceito(self):
        bruto = json.loads(_json_ia(
            walt_anos=4.42,
            evidencias=[{"campo": "walt_anos", "trecho": "Prazo médio ponderado dos contratos de 53 meses"}],
        ))
        dados, problemas = validar_extracao(bruto, TEXTO_GGRC11_MESES)
        self.assertEqual(dados["walt_anos"], 4.42)
        self.assertEqual(problemas, [])

    def test_walt_anos_e_meses_com_evidencia_e_aceito(self):
        bruto = json.loads(_json_ia(
            walt_anos=4.5,
            evidencias=[{"campo": "walt_anos", "trecho": "Prazo médio de 4 anos e 6 meses"}],
        ))
        dados, problemas = validar_extracao(bruto, TEXTO_WALT_ANOS_MESES)
        self.assertEqual(dados["walt_anos"], 4.5)
        self.assertEqual(problemas, [])

    def test_walt_em_meses_incompativel_e_descartado(self):
        bruto = json.loads(_json_ia(
            walt_anos=4.42,
            evidencias=[{"campo": "walt_anos", "trecho": "Prazo médio de 40 meses"}],
        ))
        dados, problemas = validar_extracao(
            bruto, TEXTO_GGRC11_MESES + " Prazo médio de 40 meses."
        )
        self.assertIsNone(dados["walt_anos"])
        self.assertTrue(any("walt_anos" in p for p in problemas))

    def test_prazo_carteira_cri_em_meses_com_evidencia_e_aceito(self):
        texto = (
            "Relatório Gerencial MXRF11 outubro de 2026. Fundo imobiliário de papel: "
            "Prazo médio da carteira de CRIs de 46 meses. "
            "Não há imóveis para locação nem inquilinos diretos."
        )
        bruto = json.loads(_json_ia(
            fundo_papel=True,
            prazo_medio_carteira_cri_anos=3.8,
            evidencias=[{"campo": "prazo_medio_carteira_cri_anos", "trecho": "Prazo médio da carteira de CRIs de 46 meses"}],
        ))
        dados, problemas = validar_extracao(bruto, texto)
        self.assertEqual(dados["prazo_medio_carteira_cri_anos"], 3.8)
        self.assertEqual(problemas, [])

    def test_fluxo_completo_walt_em_meses_concorda(self):
        # Regressão do caso GGRC11 do teste de 07/12/2026: o WALT estava
        # no gerencial em meses e uma das passadas não o achava. Com a
        # regra de conversão no prompt, o valor convertido sobrevive à
        # validação e a dupla checagem concorda.
        payload = _json_ia(
            walt_anos=4.42,
            evidencias=[{"campo": "walt_anos", "trecho": "Prazo médio ponderado dos contratos de 53 meses"}],
        )
        with mock.patch(
            "modules.module_ia.analisar_fatos_com_dupla_ia", _dupla_igual(payload)
        ):
            dados, metadados = extrair_dados_gerencial_dupla(
                TEXTO_GGRC11_MESES, "GGRC11"
            )
        self.assertEqual(metadados["status"], STATUS_CONCORDANTE)
        self.assertEqual(dados["walt_anos"], 4.42)


if __name__ == "__main__":
    unittest.main()

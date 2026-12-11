"""Regressões da dupla checagem de IA de documentos (caso KNRI11, 11/12/2026).

Um relatório gerencial foi classificado "Prospecto" pelas duas IAs porque
o prompt oferecia o catálogo inteiro de FII, ignorando a regra do usuário
(só "Relatorio Gerencial"), lia só a capa do PDF e confiança 0 de um
provedor derrubava o acordo mesmo com tipos iguais (caso HGLG11). No
acordo, o tipo oficial ainda podia ser sobrescrito por tipo fora da regra.

Estes testes provam o desenho corrigido sem chamar IA de verdade: os
provedores são substituídos por stubs com respostas controladas.
"""

import json
import unittest
from unittest.mock import patch

import atualizador_documentos as ad

PERMITIDOS = ("Relatorio Gerencial",)
PERMITIDOS_2 = ("Relatorio Gerencial", "Fato Relevante")


def _resposta(tipo, confianca, provedor):
    return (
        json.dumps({"tipo": tipo, "confianca": confianca}),
        provedor,
        f"modelo-{provedor}",
    )


def _dupla(r1, r2, nome="Relatorio Gerencial", permitidos=PERMITIDOS):
    prompts = []

    def _stub(prompt, **_kwargs):
        prompts.append(prompt)
        return r1, r2

    with patch.object(ad, "analisar_fatos_com_dupla_ia", _stub):
        detalhes = ad._dupla_checagem_fii(
            nome, "texto do pdf", tipos_permitidos=permitidos
        )
    return detalhes, prompts[0]


class TestPromptRestrito(unittest.TestCase):
    def test_prompt_so_oferece_permitidos_e_outro(self):
        _, prompt = _dupla(
            _resposta("Relatorio Gerencial", 95, "groq"),
            _resposta("Relatorio Gerencial", 92, "openrouter"),
        )
        self.assertIn("Relatorio Gerencial", prompt)
        self.assertIn(ad.TIPO_OUTRO_NAO_IDENTIFICADO, prompt)
        for fora in ("Prospecto", "Assembleia Geral", "Informe Mensal",
                     "Edital de Convocacao", "Regulamento"):
            self.assertNotIn(fora, prompt)


class TestAcordo(unittest.TestCase):
    def test_ia_fora_da_regra_nao_gera_acordo_nem_sobrescreve(self):
        # Caso KNRI11: as duas IAs dizem "Prospecto".
        detalhes, _ = _dupla(
            _resposta("Prospecto", 95, "groq"),
            _resposta("Prospecto", 95, "openrouter"),
        )
        self.assertFalse(detalhes["acordo"])
        self.assertEqual(detalhes["motivo"], "fora_da_regra")
        acao, tipo_final, _ = ad._decidir_tipo_documento(
            detalhes, "Relatorio Gerencial", PERMITIDOS, limiar=80
        )
        self.assertEqual(acao, "revisao")
        self.assertEqual(tipo_final, "Relatorio Gerencial")

    def test_confianca_zero_nao_derruba_acordo_com_tipos_iguais(self):
        # Caso HGLG11: tipo certo nas duas leituras, uma com confiança 0.
        detalhes, _ = _dupla(
            _resposta("Relatorio Gerencial", 92, "groq"),
            _resposta("Relatorio Gerencial", 0, "openrouter"),
        )
        self.assertTrue(detalhes["acordo"])
        self.assertEqual(detalhes["confianca"], 92)
        acao, tipo_final, _ = ad._decidir_tipo_documento(
            detalhes, "Relatorio Gerencial", PERMITIDOS, limiar=80
        )
        self.assertEqual((acao, tipo_final), ("salvar", "Relatorio Gerencial"))

    def test_leitura_unica_abaixo_do_limiar_maior_vai_para_revisao(self):
        detalhes, _ = _dupla(
            _resposta("Relatorio Gerencial", 85, "groq"),
            _resposta("Relatorio Gerencial", 0, "openrouter"),
        )
        self.assertFalse(detalhes["acordo"])
        self.assertEqual(detalhes["motivo"], "confianca_insuficiente")

    def test_outro_forca_revisao(self):
        detalhes, _ = _dupla(
            _resposta(ad.TIPO_OUTRO_NAO_IDENTIFICADO, 95, "groq"),
            _resposta(ad.TIPO_OUTRO_NAO_IDENTIFICADO, 95, "openrouter"),
        )
        self.assertFalse(detalhes["acordo"])
        acao, tipo_final, _ = ad._decidir_tipo_documento(
            detalhes, "Relatorio Gerencial", PERMITIDOS, limiar=80
        )
        self.assertEqual((acao, tipo_final), ("revisao", "Relatorio Gerencial"))

    def test_divergencia_entre_permitidos_vai_para_revisao(self):
        detalhes, _ = _dupla(
            _resposta("Fato Relevante", 95, "groq"),
            _resposta("Relatorio Gerencial", 95, "openrouter"),
            permitidos=PERMITIDOS_2,
        )
        self.assertFalse(detalhes["acordo"])
        self.assertEqual(detalhes["motivo"], "divergencia")


class TestDecisaoTipoOficial(unittest.TestCase):
    def test_acordo_divergente_do_oficial_preserva_oficial(self):
        # IA concorda num tipo permitido diferente do oficial específico:
        # desconfia e revisa, nunca sobrescreve o oficial.
        detalhes, _ = _dupla(
            _resposta("Fato Relevante", 97, "groq"),
            _resposta("Fato Relevante", 96, "openrouter"),
            permitidos=PERMITIDOS_2,
        )
        self.assertTrue(detalhes["acordo"])
        acao, tipo_final, motivo = ad._decidir_tipo_documento(
            detalhes, "Relatorio Gerencial", PERMITIDOS_2, limiar=80
        )
        self.assertEqual((acao, tipo_final), ("revisao", "Relatorio Gerencial"))
        self.assertEqual(motivo, "divergencia_tipo_oficial")

    def test_generico_reclassifica_para_permitido(self):
        detalhes, _ = _dupla(
            _resposta("Relatorio Gerencial", 97, "groq"),
            _resposta("Relatorio Gerencial", 96, "openrouter"),
            nome="Documento",
        )
        acao, tipo_final, _ = ad._decidir_tipo_documento(
            detalhes, "Documento", PERMITIDOS, limiar=90
        )
        self.assertEqual((acao, tipo_final), ("salvar", "Relatorio Gerencial"))

    def test_generico_nao_reclassifica_para_fora_da_regra(self):
        detalhes, _ = _dupla(
            _resposta("Prospecto", 97, "groq"),
            _resposta("Prospecto", 96, "openrouter"),
            nome="Documento",
        )
        acao, tipo_final, _ = ad._decidir_tipo_documento(
            detalhes, "Documento", PERMITIDOS, limiar=90
        )
        self.assertEqual(acao, "revisao")
        self.assertNotEqual(tipo_final, "Prospecto")

    def test_oficial_fora_da_regra_nao_salva(self):
        detalhes, _ = _dupla(
            _resposta("Relatorio Gerencial", 97, "groq"),
            _resposta("Relatorio Gerencial", 96, "openrouter"),
            nome="Prospecto",
        )
        acao, tipo_final, motivo = ad._decidir_tipo_documento(
            detalhes, "Prospecto", PERMITIDOS, limiar=80
        )
        self.assertEqual((acao, tipo_final), ("revisao", "Prospecto"))
        self.assertEqual(motivo, "oficial_fora_da_regra")


class TestClassificacaoSimples(unittest.TestCase):
    def test_fora_da_regra_mantem_oficial(self):
        with patch.object(
            ad, "analisar_fatos_com_ia",
            return_value=json.dumps({"tipo": "Prospecto", "confianca": 99}),
        ):
            tipo, confianca = ad.classificar_documento_com_ia(
                "Relatorio Gerencial", "texto", tipos_permitidos=PERMITIDOS
            )
        self.assertEqual((tipo, confianca), ("Relatorio Gerencial", 0))


class TestTiposPermitidos(unittest.TestCase):
    def test_normaliza_e_descarta_fora_do_catalogo(self):
        permitidos = ad._tipos_permitidos(
            "FII", ["Relatório Gerencial", "relatorio gerencial", "Inventado"]
        )
        self.assertEqual(permitidos, ("Relatorio Gerencial",))


if __name__ == "__main__":
    unittest.main()

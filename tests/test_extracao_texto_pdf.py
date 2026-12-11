"""Testes da extração de texto de PDF com OCR híbrido (item 75).

Regressão do GARE11 (09/12/2026): o gerencial de out/2026 TEM WALT 8,77
anos, vacância 0,0% e 11 inquilinos numa tabela, mas o texto_extraido
guardado tinha só 14.129 caracteres — a página de visão geral saiu como
sopa de números sem rótulo e as páginas da tabela de inquilinos não
vieram. Estes testes cobrem o caminho novo (camada de texto + OCR nas
páginas de imagem + janelas por palavra-chave) com funções puras: o OCR
real é sempre substituído por um fake, nenhum teste usa rede, banco ou
o binário do Tesseract.
"""
import unittest
from unittest import mock

from services.extracao_texto_pdf import (
    compactar_texto_gerencial,
    extrair_texto_pdf_completo,
    texto_mais_rico,
    trechos_palavras_chave,
)

TEXTO_OCR_INQUILINOS = (
    "Tabela de locatários: Grupo Carrefour 41%; BAT 18%; GPA 12% da receita."
)


def _pdf_paginas(paginas):
    """PDF em memória com uma página por item ("" = página sem texto)."""
    import fitz

    documento = fitz.open()
    for texto in paginas:
        pagina = documento.new_page()
        if texto:
            pagina.insert_text((72, 72), texto, fontsize=11)
    dados = documento.tobytes()
    documento.close()
    return dados


def _ocr_fake_inquilinos(documento, indice):
    # Só a página 1 (índice 1) é a "página de imagem" com a tabela.
    if indice == 1:
        return TEXTO_OCR_INQUILINOS
    return ""


class TestExtracaoTextoPdfCompleto(unittest.TestCase):
    def test_texto_camada_primeiro_e_ocr_na_pagina_vazia(self):
        pdf = _pdf_paginas(
            [
                "Relatório Gerencial GARE11 outubro de 2026. WAULT de 8,7 anos.",
                "",
                "VACÂNCIA 0,0% física e financeira.",
            ]
        )
        texto, stats = extrair_texto_pdf_completo(
            pdf, ocr_por_pagina=_ocr_fake_inquilinos
        )
        self.assertIn("WAULT de 8,7 anos", texto)
        self.assertIn("Grupo Carrefour 41%", texto)
        self.assertIn("VACÂNCIA 0,0%", texto)
        self.assertEqual(stats["paginas"], 3)
        self.assertEqual(stats["paginas_ocr"], 1)
        self.assertEqual(stats["paginas_com_texto"], 3)

    def test_sem_ocr_degrada_para_camada_de_texto(self):
        pdf = _pdf_paginas(
            [
                "Relatório Gerencial GARE11 outubro de 2026. WAULT de 8,7 anos.",
                "",
                "VACÂNCIA 0,0% física e financeira.",
            ]
        )
        texto, stats = extrair_texto_pdf_completo(pdf, usar_ocr=False)
        self.assertIn("WAULT de 8,7 anos", texto)
        self.assertNotIn("Carrefour", texto)
        self.assertEqual(stats["paginas_ocr"], 0)

    def test_ocr_indisponivel_nao_quebra(self):
        pdf = _pdf_paginas(["Texto da camada. " * 10, ""])
        with mock.patch(
            "services.extracao_texto_pdf.ocr_disponivel", return_value=False
        ):
            texto, stats = extrair_texto_pdf_completo(pdf)
        self.assertIn("Texto da camada", texto)
        self.assertFalse(stats["ocr_disponivel"])
        self.assertEqual(stats["paginas_ocr"], 0)

    def test_pdf_invalido_retorna_vazio_sem_levantar(self):
        texto, stats = extrair_texto_pdf_completo(b"isto nao e um pdf")
        self.assertEqual(texto, "")
        self.assertEqual(stats["paginas"], 0)

    def test_pdf_vazio_retorna_vazio(self):
        texto, _stats = extrair_texto_pdf_completo(b"")
        self.assertEqual(texto, "")


class TestTrechosPalavrasChave(unittest.TestCase):
    def test_encontra_cada_grupo_uma_vez(self):
        texto = (
            "Início do relatório. WAULT de 8,7 anos no portfólio. "
            "VACÂNCIA 0,0% física e financeira. "
            "Tabela de locatários: Grupo Carrefour 41%. "
            "Alavancagem de 6% do ativo. Fim do relatório."
        )
        trechos = trechos_palavras_chave(texto)
        rotulos = [rotulo for rotulo, _trecho in trechos]
        self.assertEqual(
            rotulos, ["wault", "vacancia", "inquilinos", "alavancagem"]
        )
        self.assertIn("WAULT de 8,7 anos", trechos[0][1])

    def test_sem_ocorrencia_retorna_vazio(self):
        self.assertEqual(trechos_palavras_chave("nada relevante aqui"), [])

    def test_janela_ancora_na_ocorrencia_com_valor(self):
        # Regressão GARE11 (item 75, 11/12/2026): a primeira ocorrência
        # de "wault" é a definição do rodapé, sem valor — a janela tem
        # que ancorar na ocorrência COM valor ("8,77 anos"), não nela.
        # Contra o código antigo este teste FALHA (a janela fica na
        # definição, a mais de 600 caracteres do valor).
        definicao = (
            "(2) wault média ponderada do prazo dos contratos vigentes "
            "de locação pela receita contratada, conforme regulamento. "
        )
        filler = "Preenchimento do relatório gerencial. " * 25
        meio = (
            "No meio do relatório o fundo apresenta prazo médio (WAULT) "
            "de 8,77 anos."
        )
        trechos = trechos_palavras_chave(definicao + filler + meio)
        self.assertEqual(
            [rotulo for rotulo, _trecho in trechos], ["wault"]
        )
        self.assertIn("8,77 anos", trechos[0][1])
        self.assertNotIn("média ponderada", trechos[0][1])

    def test_duas_janelas_por_grupo_quando_ha_dois_valores(self):
        # Contra o código antigo este teste FALHA (uma janela por grupo).
        filler = "Preenchimento do relatório gerencial. " * 25
        texto = (
            "WAULT de 8,77 anos. " + filler +
            "WAULT de 9,10 anos no trimestre seguinte."
        )
        trechos = trechos_palavras_chave(texto)
        wault = [trecho for rotulo, trecho in trechos if rotulo == "wault"]
        self.assertEqual(len(wault), 2)
        self.assertIn("8,77 anos", wault[0])
        self.assertIn("9,10 anos", wault[1])


class TestCompactarTextoGerencial(unittest.TestCase):
    def _texto_longo_com_meio(self):
        inicio = "Preenchimento do início do relatório. " * 200
        meio = (
            "No meio do relatório o fundo apresenta prazo médio (WAULT) "
            "de 8,7 anos e vacância de 0,0% física e financeira. "
            "Tabela de locatários: Grupo Carrefour 41%; BAT 18%; GPA 12%. "
            "A alavancagem do fundo é de 6% do ativo. "
        )
        fim = "Preenchimento do fim do relatório. " * 200
        return inicio + meio + fim

    def test_preserva_meio_com_palavras_chave_dentro_do_teto(self):
        texto = self._texto_longo_com_meio()
        self.assertGreater(len(texto), 3000)
        compacto = compactar_texto_gerencial(texto, limite=3000)
        self.assertLessEqual(len(compacto), 3000)
        self.assertIn("WAULT", compacto)
        self.assertIn("8,7 anos", compacto)
        self.assertIn("vacância de 0,0%", compacto)
        self.assertIn("Carrefour", compacto)
        self.assertIn("alavancagem", compacto)
        self.assertIn("[...]", compacto)

    def test_sopa_de_numeros_mantem_a_prosa(self):
        # Regressão GARE11: a página de visão geral vira sopa de números
        # sem rótulo; o valor tem que vir da prosa no meio do documento.
        sopa = "R$ R$ 2,60 0,083 31 8,20 478 9,00 8,71 8,77 0,91 572,4 "
        inicio = sopa * 40
        meio = (
            "O fundo apresenta prazo médio (WAULT) de 8,7 anos e vacância "
            "de 0,0% física e financeira, com 11 locatários. "
        )
        fim = "Preenchimento do fim do relatório. " * 200
        compacto = compactar_texto_gerencial(inicio + meio + fim, limite=3000)
        self.assertIn("prazo médio (WAULT) de 8,7 anos", compacto)
        self.assertIn("vacância de 0,0%", compacto)

    def test_texto_curto_passa_intacto(self):
        texto = "Relatório curto. WAULT de 4,47 anos."
        self.assertEqual(compactar_texto_gerencial(texto, limite=15000), texto)
        self.assertNotIn("[...]", compactar_texto_gerencial(texto, limite=15000))

    def test_compactacao_gare11_preserva_tabela_do_meio(self):
        # Regressão GARE11 (item 75, 11/12/2026): o gerencial de
        # out/2026 tem WALT 8,77 anos, vacância 0,0%, 11 inquilinos
        # nomeados e alavancagem de R$ 994MM/R$ 898MM, mas o bruto de
        # 78.104 chars virou 10.507 guardados, só início e fim — as
        # janelas ancoravam na primeira ocorrência (sumário/menu, sem
        # valor) e a deduplicação descartava essas janelas, então a
        # tabela do meio nunca aparecia. Contra o código antigo este
        # teste FALHA (o compacto é só início + fim).
        sopa = "2,60 0,083 31 8,20 478 9,00 8,71 8,77 0,91 572,4 "
        sumario = (
            "(2) wault média ponderada do prazo dos contratos vigentes "
            "de locação pela receita contratada (3) em regra cascata, "
            "conforme previsto em regulamento do fundo. "
            "imóveis e inquilinos alavancagem alavancagem perfil cris "
            "e gestão de caixa gare na fila do pão posicionamento "
            "carteiras recomendadas e demais seções do relatório. "
            "vacância física vacância financeira indicadores de ocupação "
            "do portfólio e demais métricas operacionais do fundo. "
            + sopa * 3
        )
        meio = (
            "No meio do relatório o fundo apresenta prazo médio (WAULT) "
            "de 8,77 anos e vacância de 0,0% física e financeira. "
            "Tabela de locatários: Grupo Carrefour 41%; BAT 18%; GPA 12% "
            "da receita; 11 locatários no total. "
            "Alavancagem: obrigações financeiras de R$ 994 milhões e "
            "R$ 898 milhões de CRI. "
        )
        inicio = sumario + "Preenchimento do relatório gerencial. " * 70
        fim = "Preenchimento do fim do relatório. " * 70
        compacto = compactar_texto_gerencial(inicio + meio + fim, limite=3000)
        self.assertLessEqual(len(compacto), 3000)
        self.assertIn("[...]", compacto)
        self.assertIn("8,77 anos", compacto)
        self.assertIn("vacância de 0,0%", compacto)
        self.assertIn("Carrefour 41%", compacto)
        self.assertIn("BAT 18%", compacto)
        self.assertIn("11 locatários", compacto)
        self.assertIn("994", compacto)

    def test_texto_vazio(self):
        self.assertEqual(compactar_texto_gerencial("", limite=15000), "")
        self.assertEqual(compactar_texto_gerencial(None, limite=15000), "")


class TestTextoMaisRico(unittest.TestCase):
    def test_novo_bem_maior_e_mais_rico(self):
        self.assertTrue(texto_mais_rico("x" * 1500, "x" * 1000))

    def test_novo_maior_com_marcador_novo_e_mais_rico(self):
        antigo = "Relatório gerencial. " * 60
        novo = antigo + " Tabela de locatários: Grupo Carrefour 41%."
        self.assertTrue(texto_mais_rico(novo, antigo))

    def test_novo_maior_sem_marcador_novo_nao_e_mais_rico(self):
        antigo = "Relatório gerencial. " * 60
        novo = antigo + " Preenchimento sem conteúdo novo. " * 2
        self.assertFalse(texto_mais_rico(novo, antigo))

    def test_novo_menor_sem_marcador_novo_nao_e_mais_rico(self):
        self.assertFalse(texto_mais_rico("curto", "x" * 1000))
        self.assertFalse(texto_mais_rico("x" * 900, "x" * 1000))

    def test_novo_menor_com_marcador_novo_e_mais_rico(self):
        # Regressão do GARE11 (09/12/2026): o texto antigo é sopa de
        # números sem os inquilinos e o texto novo com OCR sai mais curto
        # mas com a tabela de inquilinos — tem que valer a troca.
        antigo = "2,60 0,083 31 8,20 478 9,00 8,71 8,77 0,91 572,4 " * 250
        novo = (
            "Relatório gerencial outubro 2026. Prazo médio dos contratos "
            "WAULT 8,77 anos. Vacância 0,0%. Tabela de locatários: Grupo "
            "Carrefour 41%; BAT 18%; GPA 12% da receita. "
        ) * 20
        self.assertLess(len(novo), len(antigo))
        self.assertTrue(texto_mais_rico(novo, antigo))

    def test_novo_menor_com_marcador_acima_do_minimo_e_mais_rico(self):
        antigo = "x" * 2000
        novo = "WAULT 8,77 anos. " + "x" * 1000
        self.assertLess(len(novo), len(antigo))
        self.assertGreaterEqual(len(" ".join(novo.split())), 1000)
        self.assertTrue(texto_mais_rico(novo, antigo))

    def test_novo_menor_com_marcador_abaixo_do_minimo_nao_e_mais_rico(self):
        antigo = "x" * 2000
        novo = "WAULT 8,77 anos. " + "x" * 900
        self.assertLess(len(novo), len(antigo))
        self.assertLess(len(" ".join(novo.split())), 1000)
        self.assertFalse(texto_mais_rico(novo, antigo))

    def test_novo_minusculo_com_marcador_nao_e_mais_rico(self):
        self.assertFalse(texto_mais_rico("Tabela de inquilinos.", "x" * 1000))

    def test_novo_vazio_nunca_e_mais_rico(self):
        self.assertFalse(texto_mais_rico("", "x" * 1000))

    def test_antigo_vazio_qualquer_novo_e_mais_rico(self):
        self.assertTrue(texto_mais_rico("algum texto", ""))

    def _texto_antigo_gare11(self):
        # Formato real do GARE11 (09/12/2026, doc 1397612, conferido no
        # Neon): o texto antigo já tem as palavras-marcador, mas só como
        # menção sem valor — o "wault" é a definição do rodapé, o
        # "inquilino" e a "alavancagem" são palavras de uma linha de
        # menu, o "carrefour" é um parágrafo descritivo e a "vacância"
        # é um cabeçalho sem números. O resto é a sopa de números da
        # página de visão geral.
        sopa = "2,60 0,083 31 8,20 478 9,00 8,71 8,77 0,91 572,4 "
        rodape = (
            "(2) wault média ponderada do prazo dos contratos vigentes "
            "de locação pela receita contratada (3) em regra cascata, "
            "conforme previsto em regulamento do fundo."
        )
        menu = (
            "imóveis e inquilinos alavancagem alavancagem perfil cris "
            "e gestão de caixa gare na fila do pão posicionamento "
            "carteiras recomendadas e demais seções do relatório."
        )
        descritivo = (
            "o portfólio é composto pelo parque logístico de confins, "
            "carrefour itapevi e nova santa rita, além de outros ativos "
            "logísticos e de renda urbana distribuídos pelo país."
        )
        cabecalho = (
            "vacância física vacância financeira indicadores de ocupação "
            "do portfólio e demais métricas operacionais do fundo."
        )
        return (
            sopa * 130
            + rodape
            + " "
            + menu
            + " "
            + descritivo
            + " "
            + cabecalho
            + " "
            + sopa * 130
        )

    def test_novo_menor_com_marcador_com_valor_novo_e_mais_rico(self):
        # Regressão do GARE11, prova 3 (09/12/2026, run 48313303895): o
        # texto antigo já tinha as palavras-marcador sem nenhum valor
        # junto, e o texto novo com OCR saiu mais curto mas com a tabela
        # de verdade ("wault 8,77", "vacância 0,0%", inquilinos com %) —
        # a palavra sozinha não distingue os dois textos, o valor sim.
        antigo = self._texto_antigo_gare11()
        novo = (
            "Relatório gerencial outubro de 2026. Prazo médio dos "
            "contratos WAULT 8,77 anos. Vacância 0,0% física e "
            "financeira. Tabela de inquilinos: Grupo Carrefour 41%; "
            "BAT 18%; GPA 12% da receita. Alavancagem de 6% do ativo. "
        ) * 20
        self.assertLess(len(novo), len(antigo))
        self.assertGreaterEqual(len(" ".join(novo.split())), 1000)
        self.assertTrue(texto_mais_rico(novo, antigo))

    def test_novo_menor_com_marcador_sem_valor_nao_e_mais_rico(self):
        # Mesmas palavras-marcador do caso anterior, mas sem nenhum
        # número por perto: palavra presente não é dado presente.
        antigo = self._texto_antigo_gare11()
        novo = (
            "Relatório gerencial. WAULT média ponderada do prazo dos "
            "contratos vigentes de locação. Vacância física e "
            "financeira. Tabela de inquilinos do portfólio. "
            "Alavancagem do fundo. "
        ) * 40
        self.assertLess(len(novo), len(antigo))
        self.assertGreaterEqual(len(" ".join(novo.split())), 1000)
        self.assertFalse(texto_mais_rico(novo, antigo))


if __name__ == "__main__":
    unittest.main()

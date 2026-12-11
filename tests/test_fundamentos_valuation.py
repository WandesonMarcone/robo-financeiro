import io
import unittest
import zipfile
from datetime import date

from services.fundamentos_valuation import (
    _metrica,
    avaliar_cobertura,
    derivar_indicadores,
    extrair_demonstracoes_cvm,
)


def _zip_dfp(ano=2025):
    campos = "CNPJ_CIA;DT_REFER;DT_INI_EXERC;DT_FIM_EXERC;ORDEM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ESCALA_MOEDA\n"
    dre = campos + "\n".join([
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.01;Receita;1000;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.05;Resultado antes do financeiro;200;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11;Lucro do período;100;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.99.02.01;Lucro por ação diluído;2,00;UNIDADE",
        f"11.111.111/0001-11;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11;Outra empresa;999;MIL",
    ])
    bpp = campos + "\n".join([
        f"00.000.000/0001-91;{ano}-12-31;;{ano}-12-31;ÚLTIMO;2.03;Patrimônio Líquido;500;MIL",
        f"00.000.000/0001-91;{ano}-12-31;;{ano}-12-31;ÚLTIMO;2.01.04;Empréstimos CP;50;MIL",
        f"00.000.000/0001-91;{ano}-12-31;;{ano}-12-31;ÚLTIMO;2.02.01;Empréstimos LP;100;MIL",
    ])
    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        pacote.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv", dre.encode("latin1"))
        pacote.writestr(f"dfp_cia_aberta_BPP_con_{ano}.csv", bpp.encode("latin1"))
    return conteudo.getvalue()


def _zip_dfp_controladora(ano=2024):
    campos = "CNPJ_CIA;DT_REFER;DT_INI_EXERC;DT_FIM_EXERC;ORDEM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ESCALA_MOEDA\n"
    dre = campos + "\n".join([
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11;Lucro/Prejuízo Consolidado do Período;29171;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11.01;Atribuído a Sócios da Empresa Controladora;26480;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11.02;Atribuído a Sócios Não Controladores;2691;MIL",
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.99;Lucro por Ação;4,62;UNIDADE",
    ])
    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        pacote.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv", dre.encode("latin1"))
    return conteudo.getvalue()


def _zip_dfp_com_capital(ano=2025, ord=30, pref=20, total=50, tesouraria=5,
                         lucro_mil=100, lpa="2,00", incluir_lpa=True,
                         patrimonio_mil=None, patrimonio_ind_mil=None,
                         incluir_dre=True):
    """DFP com DRE (lucro + LPA) e arquivo de composição de capital da CVM.

    O lucro vem em MIL e o LPA em UNIDADE, como no arquivo real; a
    composição de capital não traz coluna de escala, como no arquivo real.
    """
    campos = "CNPJ_CIA;DT_REFER;DT_INI_EXERC;DT_FIM_EXERC;ORDEM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ESCALA_MOEDA\n"
    linhas = [
        f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.11;Lucro do período;{lucro_mil};MIL",
    ]
    if incluir_lpa:
        linhas.append(
            f"00.000.000/0001-91;{ano}-12-31;{ano}-01-01;{ano}-12-31;ÚLTIMO;3.99.02.01;Lucro por ação diluído;{lpa};UNIDADE"
        )
    dre = campos + "\n".join(linhas)
    campos_cap = "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;QT_ACAO_ORDIN_CAP_INTEGR;QT_ACAO_PREF_CAP_INTEGR;QT_ACAO_TOTAL_CAP_INTEGR;QT_ACAO_ORDIN_TESOURO;QT_ACAO_PREF_TESOURO;QT_ACAO_TOTAL_TESOURO\n"
    capital = campos_cap + (
        f"00.000.000/0001-91;{ano}-12-31;1;EMPRESA TESTE;{ord};{pref};{total};0;0;{tesouraria}"
    )
    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        if incluir_dre:
            pacote.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv", dre.encode("latin1"))
        else:
            # Como no ZIP real da CVM: o arquivo consolidado existe, mas sem
            # linhas deste CNPJ (ex.: CEEB3 só publica demonstração individual).
            dre_outra = campos + (
                f"11.111.111/0001-11;{ano}-12-31;{ano}-01-01;{ano}-12-31;"
                "ÚLTIMO;3.11;Outra empresa;999;MIL"
            )
            pacote.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv", dre_outra.encode("latin1"))
        if patrimonio_mil is not None:
            bpp = campos + (
                f"00.000.000/0001-91;{ano}-12-31;;{ano}-12-31;ÚLTIMO;2.03;"
                f"Patrimônio Líquido Consolidado;{patrimonio_mil};MIL"
            )
            pacote.writestr(f"dfp_cia_aberta_BPP_con_{ano}.csv", bpp.encode("latin1"))
        if patrimonio_ind_mil is not None:
            bpp_ind = campos + (
                f"00.000.000/0001-91;{ano}-12-31;;{ano}-12-31;ÚLTIMO;2.03;"
                f"Patrimônio Líquido;{patrimonio_ind_mil};MIL"
            )
            pacote.writestr(f"dfp_cia_aberta_BPP_ind_{ano}.csv", bpp_ind.encode("latin1"))
        pacote.writestr(
            f"dfp_cia_aberta_composicao_capital_{ano}.csv",
            capital.encode("latin1"),
        )
    return conteudo.getvalue()


class FundamentosValuationTest(unittest.TestCase):
    def test_plano_bancario_nao_confunde_provisoes_com_patrimonio(self):
        self.assertIsNone(_metrica("2.03", "Provisões"))
        self.assertEqual(
            _metrica("2.07.01", "Patrimônio Líquido Atribuído ao Controlador"),
            "patrimonio_liquido",
        )
        self.assertEqual(_metrica("3.99", "Lucro por Ação (R$/Ação)"), "lpa_diluido")

    def test_extrai_somente_cnpj_e_respeita_escala(self):
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp(), "BBAS3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 100_000)
        self.assertEqual(mapa["lpa_diluido"]["valor"], 2.0)
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 500_000)
        self.assertTrue(all(item["ticker"] == "BBAS3" for item in fatos))

    def test_corrige_escala_capital_em_milhares(self):
        # Lucro 100 MIL (100.000) / LPA 2,00 -> ~50.000 ações implícitas;
        # capital informado como 50 (milhares) é multiplicado por 1000.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(), "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_ordinarias"]["valor"], 30_000)
        self.assertEqual(mapa["acoes_preferenciais"]["valor"], 20_000)
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_tesouraria"]["valor"], 5_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)
        self.assertEqual(mapa["lucro_liquido"]["valor"], 100_000)

    def test_nao_corrige_escala_quando_quantidade_ja_esta_em_unidades(self):
        # Quantidade informada em unidades (50.000) coincide com o implícito.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(ord=30_000, pref=20_000, total=50_000,
                                 tesouraria=5_000),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)

    def test_nao_corrige_escala_em_reestruturacao(self):
        # Razão 0,26 (implícito 50.000, informado 192.308) não está na banda
        # de milhares: reestruturação, não erro de unidade.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(ord=192_308, pref=0, total=192_308,
                                 tesouraria=0),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 192_308)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 192_308)

    def test_nao_corrige_escala_sem_lpa_e_sem_patrimonio_no_lote(self):
        # Mudança de comportamento (fallback de escala): sem LPA a decisão
        # passa ao patrimônio líquido do lote (ver testes abaixo). Sem LPA
        # E sem patrimônio não há sinal oficial de magnitude: a quantidade
        # fica como veio, como antes.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(incluir_lpa=False),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45)

    def test_fallback_escala_lucro_presente_lpa_zero(self):
        # Caso SANB4: lucro presente, LPA 0 na DRE da CVM. O VPA implícito
        # bruto (PL 500.000 / 45 = 11.111) só é plausível se a quantidade
        # veio em milhares: corrige por 1000.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(lpa="0,00", patrimonio_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 500_000)

    def test_fallback_escala_lucro_e_lpa_zero(self):
        # Caso CSUD3: lucro e LPA zerados no lote; o PL decide sozinho.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(lucro_mil=0, lpa="0,00", patrimonio_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)

    def test_fallback_escala_somente_composicao_com_pl_individual(self):
        # Caso CEEB3: sem demonstrações consolidadas no lote. O PL da
        # demonstração individual do mesmo ZIP serve só como referência de
        # magnitude e NÃO é persistido como fato.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(incluir_dre=False, patrimonio_ind_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)
        self.assertNotIn("patrimonio_liquido", mapa)

    def test_fallback_nao_toca_quantidade_em_unidades(self):
        # Caso ASAI3/2024: quantidade já em unidades (ex-tesouraria 45.000)
        # e VPA implícito bruto plausível (500.000/45.000 = 11,11): não toca.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(ord=30_000, pref=20_000, total=50_000,
                                 tesouraria=5_000, lpa="0,00",
                                 patrimonio_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)

    def test_fallback_nao_decide_com_patrimonio_negativo(self):
        # PL negativo não é sinal de magnitude: não corrige.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(lucro_mil=0, lpa="0,00", patrimonio_mil=-500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50)

    def test_fallback_nao_decide_fora_da_banda(self):
        # VPA implícito bruto abaixo de 1.000 (PL 20.000/45 = 444) pode ser
        # VPA real alto em unidades; acima de 500.000 (PL 50.000.000/45)
        # nem dividido por 1000 fica plausível. Nos dois casos, não toca.
        for patrimonio_mil in (20, 50_000):
            fatos = extrair_demonstracoes_cvm(
                _zip_dfp_com_capital(lucro_mil=0, lpa="0,00",
                                     patrimonio_mil=patrimonio_mil),
                "TEST3", "00.000.000/0001-91", "DFP", 2025,
            )
            mapa = {item["metrica"]: item for item in fatos}
            self.assertEqual(mapa["acoes_emitidas"]["valor"], 50)

    def test_fallback_nao_sobrepoe_sinal_primario(self):
        # Lucro/LPA presentes e razão ~1 (unidades) decidem: mesmo com VPA
        # implícito bruto na banda do fallback, não multiplica. Protege
        # reestruturações e companhias de VPA real alto.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(ord=30, pref=20, total=50, tesouraria=5,
                                 lucro_mil=1, lpa="22,22",
                                 patrimonio_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45)

    def test_prioriza_lucro_atribuido_a_controladora(self):
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_controladora(), "BBAS3", "00.000.000/0001-91", "DFP", 2024,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 26_480_000)
        self.assertEqual(mapa["lucro_liquido"]["conta_codigo"], "3.11.01")

    def test_nao_le_lpa_de_fluxo_de_caixa_por_descricao(self):
        campos = "CNPJ_CIA;DT_REFER;DT_INI_EXERC;DT_FIM_EXERC;ORDEM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ESCALA_MOEDA\n"
        dfc = campos + "00.000.000/0001-91;2025-12-31;2025-01-01;2025-12-31;ÚLTIMO;6.01.01.05;Lucro por Ação Diluído;99877;UNIDADE\n"
        conteudo = io.BytesIO()
        with zipfile.ZipFile(conteudo, "w") as pacote:
            pacote.writestr("dfp_cia_aberta_DFC_MI_con_2025.csv", dfc.encode("latin1"))
        fatos = extrair_demonstracoes_cvm(
            conteudo.getvalue(), "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        self.assertNotIn("lpa_diluido", {f["metrica"] for f in fatos})

    def test_deriva_lpa_vpa_payout_crescimento_e_divida(self):
        fundamentos = []
        proventos = []
        for ano in range(2021, 2026):
            periodo = date(ano, 12, 31)
            valores = {
                "lucro_liquido": 100_000 + (ano - 2021) * 10_000,
                "lpa_diluido": 2 + (ano - 2021) * 0.2,
                "patrimonio_liquido": 500_000,
                "divida_curto_prazo": 50_000,
                "divida_longo_prazo": 100_000,
                "caixa_equivalentes": 20_000,
            }
            for metrica, valor in valores.items():
                fundamentos.append({"periodo_fim": periodo, "periodicidade": "ANUAL", "metrica": metrica, "valor": valor})
            proventos.append({"data_ex": date(ano, 6, 1), "valor_unitario": 1.0})
        indicadores = derivar_indicadores("BBAS3", "ACAO", fundamentos, proventos)
        nomes = {item["indicador"] for item in indicadores}
        self.assertTrue({"lpa", "vpa", "roe", "dpa", "payout", "crescimento_lpa_5a", "divida_liquida"} <= nomes)

    def test_normaliza_lpa_anterior_ao_desdobramento(self):
        fundamentos = [
            {"periodo_fim": date(2023, 12, 31), "periodicidade": "ANUAL", "metrica": "lpa_diluido", "valor": 10.0},
            {"periodo_fim": date(2024, 12, 31), "periodicidade": "ANUAL", "metrica": "lpa_diluido", "valor": 6.0},
        ]
        eventos = [{
            "data_referencia": date(2024, 4, 15),
            "tipo": "DESDOBRAMENTO_OU_GRUPAMENTO",
            "fator": 2.0,
        }]
        indicadores = derivar_indicadores(
            "BBAS3", "ACAO", fundamentos, eventos=eventos,
        )
        lpas = {
            item["exercicio"]: item["valor"]
            for item in indicadores if item["indicador"] == "lpa"
        }
        self.assertEqual(lpas[2023], 5.0)
        self.assertEqual(lpas[2024], 6.0)

    def test_nao_deriva_vpa_sem_confirmacao_da_classe(self):
        fundamentos = [{
            "periodo_fim": date(2025, 12, 31), "periodicidade": "ANUAL",
            "metrica": metrica, "valor": valor,
        } for metrica, valor in {
            "lucro_liquido": 100_000, "lpa_diluido": 2.0,
            "patrimonio_liquido": 500_000,
            "acoes_circulacao_ex_tesouraria": 50_000,
        }.items()]
        indicadores = derivar_indicadores(
            "UNIT11", "ACAO", fundamentos, permitir_vpa=False,
        )
        self.assertNotIn("vpa", {item["indicador"] for item in indicadores})

    def test_banco_bloqueia_fcff_e_preserva_fcfe(self):
        periodo = date(2025, 12, 31)
        indicadores = [
            {"periodo_fim": periodo, "indicador": metrica}
            for metrica in {
                "receita_liquida", "ebit", "taxa_imposto_efetiva", "depreciacao_amortizacao",
                "capex", "variacao_capital_giro", "divida_liquida", "acoes_media_diluida",
                "fluxo_caixa_operacional", "captacao_liquida_divida",
            }
        ]
        cobertura = avaliar_cobertura("BBAS3", "ACAO", [], indicadores, setor="Bancos e serviços financeiros")
        por_metodo = {item["metodo"]: item for item in cobertura}
        self.assertEqual(por_metodo["DCF_FCFF"]["status"], "NAO_APLICAVEL")
        self.assertEqual(por_metodo["DCF_FCFE"]["status"], "PARCIAL")


if __name__ == "__main__":
    unittest.main()


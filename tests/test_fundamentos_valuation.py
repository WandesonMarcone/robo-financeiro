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



def _zip_dfp_linhas(ano, dre_con=(), bpp_con=(), dre_ind=(), bpp_ind=()):
    """ZIP DFP mínimo a partir de linhas (conta, descrição, valor) por arquivo.

    Valores já no formato do arquivo real (MIL para valores monetários,
    UNIDADE para LPA, vírgula decimal quando necessário).
    """
    campos = "CNPJ_CIA;DT_REFER;DT_INI_EXERC;DT_FIM_EXERC;ORDEM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ESCALA_MOEDA\n"

    def montar(linhas, bpp=False):
        saida = []
        for conta, descricao, valor in linhas:
            escala = "UNIDADE" if conta.startswith("3.99") else "MIL"
            inicio = "" if bpp else f"{ano}-01-01"
            saida.append(
                f"00.000.000/0001-91;{ano}-12-31;{inicio};{ano}-12-31;"
                f"ÚLTIMO;{conta};{descricao};{valor};{escala}"
            )
        return campos + "\n".join(saida)

    conteudo = io.BytesIO()
    with zipfile.ZipFile(conteudo, "w") as pacote:
        if dre_con:
            pacote.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv",
                            montar(dre_con).encode("latin1"))
        if bpp_con:
            pacote.writestr(f"dfp_cia_aberta_BPP_con_{ano}.csv",
                            montar(bpp_con, bpp=True).encode("latin1"))
        if dre_ind:
            pacote.writestr(f"dfp_cia_aberta_DRE_ind_{ano}.csv",
                            montar(dre_ind).encode("latin1"))
        if bpp_ind:
            pacote.writestr(f"dfp_cia_aberta_BPP_ind_{ano}.csv",
                            montar(bpp_ind, bpp=True).encode("latin1"))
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
        # Caso CEEB3: sem demonstrações consolidadas no lote. Mudança de
        # comportamento (item 3, 2026-12-11): o PL individual agora é
        # gravado como fato com escopo INDIVIDUAL pelo fallback restrito
        # (antes servia só de referência de magnitude e era descartado,
        # deixando companhias só-individuais como ABCB4 sem PL/VPA). A
        # correção de escala continua valendo.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_com_capital(incluir_dre=False, patrimonio_ind_mil=500),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["acoes_emitidas"]["valor"], 50_000)
        self.assertEqual(mapa["acoes_circulacao_ex_tesouraria"]["valor"], 45_000)
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 500_000)
        self.assertEqual(mapa["patrimonio_liquido"]["escopo"], "INDIVIDUAL")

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


    def test_lucro_atribuido_zerado_nao_vence_consolidado(self):
        # Caso CSUD3/SBSP3/RSUL4/SEER3 (DFP 2025 real): a 3.11 traz o
        # lucro real e a 3.11.01 vem zerada na CVM. Antes, o bônus +20
        # da linha atribuída valia mesmo com valor 0 (prioridade 21) e
        # vencia a 3.11 (12), gravando lucro_liquido = 0. O LPA também é
        # 0 nas duas demonstrações (CSUD3): continua 0, não se inventa.
        for dre_con in (
            [  # ordem do arquivo real: 3.11 antes da 3.11.01
                ("3.11", "Lucro/Prejuízo Consolidado do Período", "106051"),
                ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "0"),
                ("3.11.02", "Atribuído a Sócios Não Controladores", "0"),
                ("3.99.01", "Lucro Básico por Ação", "0"),
                ("3.99.02", "Lucro Diluído por Ação", "0"),
            ],
            [  # ordem inversa: zero nunca sobrescreve não-zero
                ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "0"),
                ("3.11", "Lucro/Prejuízo Consolidado do Período", "106051"),
            ],
        ):
            fatos = extrair_demonstracoes_cvm(
                _zip_dfp_linhas(
                    2025, dre_con=dre_con,
                    bpp_con=[("2.03", "Patrimônio Líquido Consolidado", "465112")],
                    dre_ind=[
                        ("3.11", "Lucro/Prejuízo do Período", "106051"),
                        ("3.99.01.01", "ON", "0"),
                        ("3.99.02.01", "ON", "0"),
                    ],
                ),
                "CSUD3", "00.000.000/0001-91", "DFP", 2025,
            )
            mapa = {item["metrica"]: item for item in fatos}
            self.assertEqual(mapa["lucro_liquido"]["valor"], 106_051_000)
            self.assertEqual(mapa["lucro_liquido"]["conta_codigo"], "3.11")
            self.assertEqual(mapa["lucro_liquido"]["escopo"], "CONSOLIDADO")
            if "lpa_diluido" in mapa:
                self.assertEqual(mapa["lpa_diluido"]["valor"], 0)

    def test_lucro_genuinamente_zero_continua_zero(self):
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_linhas(
                2025,
                dre_con=[
                    ("3.11", "Lucro/Prejuízo Consolidado do Período", "0"),
                    ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "0"),
                ],
                dre_ind=[("3.11", "Lucro/Prejuízo do Período", "0")],
            ),
            "TEST3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 0)
        self.assertEqual(mapa["lucro_liquido"]["escopo"], "CONSOLIDADO")

    def test_lpa_consolidado_zerado_preenche_do_individual(self):
        # Caso MDNE3/RECV3/VIVT3/WIZC3 (DFP 2025 real): linhas 3.99*
        # consolidadas zeradas, LPA real só nos filhos ON da DRE
        # individual. Lucro e PL consolidados reais NÃO são sobrescritos
        # pelos individuais (diferem quando há não controladores).
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_linhas(
                2025,
                dre_con=[
                    ("3.11", "Lucro/Prejuízo Consolidado do Período", "420173"),
                    ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "420445"),
                    ("3.99", "Lucro por Ação - (Reais / Ação)", "0"),
                    ("3.99.01", "Lucro Básico por Ação", "0"),
                    ("3.99.01.01", "ON", "0"),
                    ("3.99.02", "Lucro Diluído por Ação", "0"),
                ],
                bpp_con=[("2.03", "Patrimônio Líquido Consolidado", "1516559")],
                dre_ind=[
                    ("3.11", "Lucro/Prejuízo do Período", "420445"),
                    ("3.99.01", "Lucro Básico por Ação", "0"),
                    ("3.99.01.01", "ON", "4,97095"),
                    ("3.99.02", "Lucro Diluído por Ação", "0"),
                    ("3.99.02.01", "ON", "4,95133"),
                ],
                bpp_ind=[("2.03", "Patrimônio Líquido", "1518151")],
            ),
            "MDNE3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lpa_basico"]["valor"], 4.97095)
        self.assertEqual(mapa["lpa_diluido"]["valor"], 4.95133)
        self.assertEqual(mapa["lpa_diluido"]["escopo"], "INDIVIDUAL")
        self.assertEqual(mapa["lucro_liquido"]["valor"], 420_445_000)
        self.assertEqual(mapa["lucro_liquido"]["escopo"], "CONSOLIDADO")
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 1_516_559_000)
        self.assertEqual(mapa["patrimonio_liquido"]["escopo"], "CONSOLIDADO")

    def test_consolidado_todo_zerado_preenche_do_individual(self):
        # Caso TIMS3 2024/2025 (DFP real): DRE/BPP consolidados
        # inteiramente zerados (118 linhas do BPP e 31 da DRE em zero),
        # demonstração individual real. Lucro, PL e LPA vêm do
        # individual, rotulados; receita individual NÃO entra.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_linhas(
                2025,
                dre_con=[
                    ("3.01", "Receita de Venda de Bens e/ou Serviços", "0"),
                    ("3.11", "Lucro/Prejuízo Consolidado do Período", "0"),
                    ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "0"),
                    ("3.99.01.01", "ON", "0"),
                    ("3.99.02.01", "ON", "0"),
                ],
                bpp_con=[("2.03", "Patrimônio Líquido Consolidado", "0")],
                dre_ind=[
                    ("3.01", "Receita de Venda de Bens e/ou Serviços", "26624721"),
                    ("3.11", "Lucro/Prejuízo do Período", "4311984"),
                    ("3.99.01.01", "ON", "1,79"),
                    ("3.99.02.01", "ON", "1,78"),
                ],
                bpp_ind=[("2.03", "Patrimônio Líquido", "23977391")],
            ),
            "TIMS3", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 4_311_984_000)
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 23_977_391_000)
        self.assertEqual(mapa["lpa_basico"]["valor"], 1.79)
        self.assertEqual(mapa["lpa_diluido"]["valor"], 1.78)
        for metrica in ("lucro_liquido", "patrimonio_liquido", "lpa_diluido"):
            self.assertEqual(mapa[metrica]["escopo"], "INDIVIDUAL")
        # Receita consolidada zerada continua zerada: o fallback é
        # restrito a lucro/LPA/PL, não mistura demonstrações.
        self.assertEqual(mapa["receita_liquida"]["valor"], 0)
        self.assertEqual(mapa["receita_liquida"]["escopo"], "CONSOLIDADO")

    def test_somente_individual_bancario_preenche_lucro_e_pl(self):
        # Caso ABCB4 2024/2025 (DFP real): sem linhas consolidadas do
        # CNPJ; PL individual em 2.07 "Patrimônio Líquido" (plano
        # bancário) e lucro individual na 3.11. LPA é 0 também no
        # individual: nenhum fato de LPA é fabricado.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_linhas(
                2025,
                dre_ind=[
                    ("3.11", "Lucro ou Prejuízo Líquido do Período", "1002000"),
                    ("3.99", "Lucro por Ação (R$/Ação)", "0"),
                    ("3.99.01", "Lucro Básico por Ação", "0"),
                    ("3.99.02", "Lucro Diluído por Ação", "0"),
                ],
                bpp_ind=[
                    ("2.03", "Provisões", "0"),
                    ("2.07", "Patrimônio Líquido", "6758948"),
                ],
            ),
            "ABCB4", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 1_002_000_000)
        self.assertEqual(mapa["lucro_liquido"]["escopo"], "INDIVIDUAL")
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 6_758_948_000)
        self.assertEqual(mapa["patrimonio_liquido"]["conta_codigo"], "2.07")
        self.assertNotIn("lpa_basico", mapa)
        self.assertNotIn("lpa_diluido", mapa)

    def test_banco_lpa_individual_sem_trocar_lucro_consolidado(self):
        # Caso BPAC11 (DFP 2025 real): lucro consolidado atribuído na
        # 3.09.01 (plano bancário), LPA consolidado zerado e LPA real só
        # na linha genérica 3.99 da DRE individual; o lucro individual
        # (3.13) difere do consolidado e NÃO pode substituí-lo.
        fatos = extrair_demonstracoes_cvm(
            _zip_dfp_linhas(
                2025,
                dre_con=[
                    ("3.09", "Lucro/Prejuízo Consolidado do Período", "16663803"),
                    ("3.09.01", "Atribuído a Sócios da Empresa Controladora", "16005964"),
                    ("3.09.02", "Atribuído a Sócios Não Controladores", "657839"),
                    ("3.99", "Lucro por Ação - (R$ / Ação)", "0"),
                    ("3.99.01", "Lucro Básico por Ação", "0"),
                    ("3.99.02", "Lucro Diluído por Ação", "0"),
                ],
                bpp_con=[("2.08", "Patrimônio Líquido Consolidado", "80293552")],
                dre_ind=[
                    ("3.11", "Reversão dos Juros sobre Capital Próprio", "0"),
                    ("3.13", "Lucro/Prejuízo do Período", "15947050"),
                    ("3.99", "Lucro por Ação - (R$ / Ação)", "1,40"),
                ],
                bpp_ind=[("2.05", "Patrimônio Líquido", "69969626")],
            ),
            "BPAC11", "00.000.000/0001-91", "DFP", 2025,
        )
        mapa = {item["metrica"]: item for item in fatos}
        self.assertEqual(mapa["lucro_liquido"]["valor"], 16_005_964_000)
        self.assertEqual(mapa["lucro_liquido"]["conta_codigo"], "3.09.01")
        self.assertEqual(mapa["lucro_liquido"]["escopo"], "CONSOLIDADO")
        self.assertEqual(mapa["patrimonio_liquido"]["valor"], 80_293_552_000)
        self.assertEqual(mapa["lpa_diluido"]["valor"], 1.40)
        self.assertEqual(mapa["lpa_diluido"]["escopo"], "INDIVIDUAL")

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
        # Semântica nova (VPA por empresa, confirmado pelo usuário em
        # 2026-12-11): permitir_vpa=False continua significando "nem ticker
        # único nem total oficial da empresa confirmado" e nenhum VPA é
        # derivado. O que mudou é quem passa False: multi-classe COM total
        # oficial passa "EMPRESA" (ver testes abaixo), não mais False.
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

    @staticmethod
    def _fundamentos_vpa(lucro=100_000, lpa=2.0, patrimonio=500_000,
                         quantidade=50_000):
        valores = {
            "lucro_liquido": lucro, "lpa_diluido": lpa,
            "patrimonio_liquido": patrimonio,
            "acoes_circulacao_ex_tesouraria": quantidade,
        }
        return [{
            "periodo_fim": date(2025, 12, 31), "periodicidade": "ANUAL",
            "metrica": metrica, "valor": valor,
        } for metrica, valor in valores.items() if valor is not None]

    def test_vpa_empresa_multiclasse_mesmo_valor_e_rotulo(self):
        # ON e PN da mesma empresa: o VPA é PL / total ex-tesouraria da
        # empresa, idêntico nos dois tickers e rotulado como da empresa.
        fundamentos = self._fundamentos_vpa()
        vpas = {}
        for ticker in ("TEST3", "TEST4"):
            indicadores = derivar_indicadores(
                ticker, "ACAO", fundamentos, permitir_vpa="EMPRESA",
            )
            vpa = next(i for i in indicadores if i["indicador"] == "vpa")
            vpas[ticker] = vpa
            self.assertEqual(vpa["valor"], 500_000 / 50_000)
            self.assertEqual(
                vpa["entradas"]["origem"], "COMPOSICAO_CAPITAL_EMPRESA",
            )
            self.assertEqual(vpa["entradas"]["nivel"], "EMPRESA")
            self.assertEqual(vpa["entradas"]["acoes"], 50_000)
        self.assertEqual(vpas["TEST3"]["valor"], vpas["TEST4"]["valor"])

    def test_vpa_ticker_unico_inalterado(self):
        # Ticker único: mesmo valor e mesmas entradas de antes da mudança
        # (origem COMPOSICAO_CAPITAL, sem rótulo de empresa).
        for permitir in (True, "TICKER"):
            indicadores = derivar_indicadores(
                "TEST3", "ACAO", self._fundamentos_vpa(),
                permitir_vpa=permitir,
            )
            vpa = next(i for i in indicadores if i["indicador"] == "vpa")
            self.assertEqual(vpa["valor"], 10.0)
            self.assertEqual(
                vpa["entradas"],
                {"patrimonio_liquido": 500_000, "acoes": 50_000,
                 "origem": "COMPOSICAO_CAPITAL"},
            )

    def test_vpa_lpa_zero_quantidade_normalizada(self):
        # Caso SANB3/SANB4/SANB11 (e DEXP3/DEXP4): LPA 0 na DRE da CVM,
        # lucro e PL presentes, quantidade já normalizada para unidades
        # pelo fallback de escala. A guarda não pode bloquear pelo LPA 0:
        # o VPA implícito (16,75) está na banda sã.
        fundamentos = self._fundamentos_vpa(
            lucro=12_766_035_000, lpa=0.0,
            patrimonio=125_173_530_000, quantidade=7_471_200_000,
        )
        indicadores = derivar_indicadores(
            "SANB4", "ACAO", fundamentos, permitir_vpa="EMPRESA",
        )
        vpa = next(i for i in indicadores if i["indicador"] == "vpa")
        self.assertAlmostEqual(vpa["valor"], 16.7541, places=3)
        self.assertEqual(vpa["entradas"]["nivel"], "EMPRESA")

    def test_vpa_lpa_zero_escala_errada_bloqueia(self):
        # LPA 0 mas quantidade ainda em milhares (VPA implícito 16.754,
        # acima da banda sã de R$ 1.000): continua bloqueado, não deriva
        # VPA 1000x maior.
        fundamentos = self._fundamentos_vpa(
            lucro=12_766_035_000, lpa=0.0,
            patrimonio=125_173_530_000, quantidade=7_471_200,
        )
        indicadores = derivar_indicadores(
            "SANB4", "ACAO", fundamentos, permitir_vpa="EMPRESA",
        )
        self.assertNotIn("vpa", {i["indicador"] for i in indicadores})

    def test_vpa_escala_errada_com_lucro_lpa_bloqueia(self):
        # Lucro/LPA presentes indicando quantidade em milhares (razão
        # ~1000): a guarda primária continua bloqueando, mesmo com VPA
        # implícito que cairia na banda do fallback.
        fundamentos = self._fundamentos_vpa(
            lucro=100_000_000, lpa=2.0,
            patrimonio=500_000, quantidade=50,
        )
        indicadores = derivar_indicadores(
            "TEST4", "ACAO", fundamentos, permitir_vpa="EMPRESA",
        )
        self.assertNotIn("vpa", {i["indicador"] for i in indicadores})

    def test_elegibilidade_vpa_por_empresa(self):
        from services.fundamentos_valuation import _elegibilidade_vpa

        def factory(tickers, total_oficial):
            class Resultado:
                def mappings(self):
                    return self

                def first(self):
                    return {"tickers": tickers,
                            "total_oficial": total_oficial}

            class Sessao:
                def execute(self, *args, **kwargs):
                    return Resultado()

                def close(self):
                    pass

            return lambda: Sessao()

        cadastro = {"classe": "ACAO", "cnpj": "00000000000191"}
        # Multi-classe com total oficial confirmado -> VPA da empresa.
        self.assertEqual(
            _elegibilidade_vpa(factory(2, True), cadastro), "EMPRESA",
        )
        self.assertEqual(
            _elegibilidade_vpa(factory(3, True), cadastro), "EMPRESA",
        )
        # Multi-classe SEM total oficial -> inelegível (limpar_vpa apaga).
        self.assertIsNone(_elegibilidade_vpa(factory(2, False), cadastro))
        # Ticker único -> comportamento de sempre, com ou sem total.
        self.assertEqual(
            _elegibilidade_vpa(factory(1, False), cadastro), "TICKER",
        )
        # CNPJ sem tickers no cadastro -> inelegível, como antes.
        self.assertIsNone(_elegibilidade_vpa(factory(0, True), cadastro))
        # Fora de ACAO, mantém a permissão anterior.
        self.assertEqual(
            _elegibilidade_vpa(factory(2, False), {"classe": "FII"}),
            "TICKER",
        )

        def factory_erro():
            raise RuntimeError("sem banco")

        # Sem confirmação, não fabrica VPA (regra conservadora anterior).
        self.assertIsNone(_elegibilidade_vpa(factory_erro, cadastro))

    def test_limpar_vpa_continua_para_inelegivel(self):
        from unittest.mock import patch

        from services.fundamentos_valuation import _persistir

        class Sessao:
            def __init__(self):
                self.comandos = []

            def execute(self, comando, parametros=None):
                self.comandos.append((str(comando), parametros))

        with patch(
            "services.fundamentos_consolidados.persistir_grupos",
        ), patch("services.capital_emissor.persistir_observacoes"):
            sessao = Sessao()
            _persistir(sessao, [], [], [], limpar_vpa_tickers=("UNIT11",))
            remocoes = [c for c, _ in sessao.comandos if "'vpa'" in c]
            self.assertEqual(len(remocoes), 1)
            # Elegível (ticker único ou empresa): nada é apagado.
            sessao = Sessao()
            _persistir(sessao, [], [], [], limpar_vpa_tickers=())
            self.assertEqual(
                [c for c, _ in sessao.comandos if "'vpa'" in c], [],
            )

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


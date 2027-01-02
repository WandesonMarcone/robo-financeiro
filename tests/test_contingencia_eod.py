"""Confirma que a contingência EOD não inventa pregão nem duplica coleta."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from scripts.persistir_fechamento_eod import (
    codigo_saida, executar, validar_frescor_planilha,
)


AGORA = datetime(2026, 11, 16, 20, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


def vela(indice, dia):
    return {"indice": indice, "data_pregao": dia, "fechamento": 100.0}


class TesteFechamentoContingencia(unittest.TestCase):
    def test_sem_vela_do_dia_nao_grava(self):
        chamadas = []
        resultado = executar(
            AGORA,
            buscar_indices=lambda: [vela("Ibovespa", date(2026, 11, 13))],
            abrir_planilha=lambda: chamadas.append("planilha"),
            salvar_snapshots=lambda *_: chamadas.append("snapshots"),
            salvar_indices=lambda *_: chamadas.append("indices"),
        )
        self.assertEqual(resultado["status"], "sem_pregao_confirmado")
        self.assertEqual(chamadas, [])

    def test_duas_velas_do_dia_gravam_uma_vez_cada(self):
        datas = []
        resultado = executar(
            AGORA,
            buscar_indices=lambda: [vela("Ibovespa", AGORA.date()),
                                    vela("IFIX", AGORA.date())],
            abrir_planilha=lambda: "planilha",
            validar_planilha=lambda *_: None,
            salvar_snapshots=lambda planilha, data: {
                "acoes_gravadas": 70, "fiis_gravados": 33
            },
            salvar_indices=lambda registros, data: datas.append(
                (registros[0]["indice"], data)
            ),
            auditar_cobertura=lambda *_: {"completa": True},
        )
        self.assertEqual(resultado["status"], "gravado")
        self.assertEqual(datas, [
            ("IFIX", AGORA.date()), ("Ibovespa", AGORA.date())
        ])

    def test_cadastro_incompleto_falha_mas_preserva_indices(self):
        indices = []
        with self.assertRaisesRegex(RuntimeError, "KNCR11"):
            executar(
                AGORA,
                buscar_indices=lambda: [vela("Ibovespa", AGORA.date()),
                                        vela("IFIX", AGORA.date())],
                abrir_planilha=lambda: "planilha",
                validar_planilha=lambda *_: None,
                salvar_snapshots=lambda *_: {
                    "acoes_gravadas": 70, "fiis_gravados": 33,
                    "omitidos_sem_ativo": 1, "omitidos_sem_dados": 0,
                    "tickers_sem_ativo": {"acoes": [], "fiis": ["KNCR11"]},
                },
                salvar_indices=lambda registros, *_: indices.append(registros[0]["indice"]),
                auditar_cobertura=lambda *_: {"completa": True},
            )
        self.assertEqual(indices, ["IFIX", "Ibovespa"])

    def test_catalogo_divergente_falha_apos_persistir_indices(self):
        indices = []
        with self.assertRaisesRegex(RuntimeError, "Cobertura EOD divergente"):
            executar(
                AGORA,
                buscar_indices=lambda: [vela("Ibovespa", AGORA.date()),
                                        vela("IFIX", AGORA.date())],
                abrir_planilha=lambda: "planilha",
                validar_planilha=lambda *_: None,
                salvar_snapshots=lambda *_: {"acoes_gravadas": 60, "fiis_gravados": 64},
                salvar_indices=lambda registros, *_: indices.append(registros[0]["indice"]),
                auditar_cobertura=lambda *_: {
                    "completa": False,
                    "esperados": {"acoes": 60, "fiis": 64},
                    "gravados": {"acoes": 59, "fiis": 63},
                    "faltantes": {"acoes": ["PETR4"], "fiis": ["KNCR11"]},
                },
            )
        self.assertEqual(indices, ["IFIX", "Ibovespa"])

    def test_orfaos_sem_cotacao_na_data_aguardam_importacao_sem_falhar(self):
        # Regressão 15/12/2026: às 19:15 os 20 órfãos fora da planilha
        # ainda não têm cotação do pregão (importação é às 02:00 do dia
        # seguinte). Isso não é falha da coleta nem pode gerar aviso.
        resultado = executar(
            AGORA,
            buscar_indices=lambda: [vela("Ibovespa", AGORA.date()),
                                    vela("IFIX", AGORA.date())],
            abrir_planilha=lambda: "planilha",
            validar_planilha=lambda *_: None,
            salvar_snapshots=lambda *_: {"acoes_gravadas": 97,
                                         "fiis_gravados": 34},
            salvar_indices=lambda *_: None,
            auditar_cobertura=lambda *_: {
                "completa": False,
                "esperados": {"acoes": 116, "fiis": 33},
                "gravados": {"acoes": 96, "fiis": 32},
                "faltantes": {"acoes": ["ASAI3"], "fiis": ["RZTR11"]},
                "faltantes_sem_cotacao_na_data": {
                    "acoes": ["ASAI3"], "fiis": ["RZTR11"]},
            },
        )
        self.assertEqual(resultado["status"],
                         "gravado_aguardando_importacao")

    def test_faltante_com_cotacao_na_data_continua_falha(self):
        # Cotação do pregão já importada e snapshot faltando: a
        # completude deveria ter gravado — falha de verdade.
        with self.assertRaisesRegex(RuntimeError, "Cobertura EOD divergente"):
            executar(
                AGORA,
                buscar_indices=lambda: [vela("Ibovespa", AGORA.date()),
                                        vela("IFIX", AGORA.date())],
                abrir_planilha=lambda: "planilha",
                validar_planilha=lambda *_: None,
                salvar_snapshots=lambda *_: {"acoes_gravadas": 97,
                                             "fiis_gravados": 34},
                salvar_indices=lambda *_: None,
                auditar_cobertura=lambda *_: {
                    "completa": False,
                    "esperados": {"acoes": 116, "fiis": 33},
                    "gravados": {"acoes": 96, "fiis": 32},
                    "faltantes": {"acoes": ["ASAI3"], "fiis": []},
                    "faltantes_sem_cotacao_na_data": {
                        "acoes": [], "fiis": []},
                },
            )

    def test_planilha_antiga_nao_pode_ser_datada_como_pregao_novo(self):
        class Aba:
            def __init__(self, carimbos, coluna):
                self.linhas = [["Ticker"]] + [
                    ["PETR4"] + [""] * (coluna - 1) + [valor] for valor in carimbos
                ]

            def get_all_values(self):
                return self.linhas

        class Planilha:
            def worksheet(self, nome):
                coluna = 32 if nome == "BD_Acoes" else 17
                return Aba(["OK 13/11 19:30", "OK 13/11 19:45"], coluna)

        with self.assertRaisesRegex(RuntimeError, "atualização intradiária"):
            validar_frescor_planilha(Planilha(), AGORA.date())

    def test_carimbo_da_madrugada_seguinte_conta_para_o_pregao(self):
        """O ciclo pode terminar depois da meia-noite: carimbo 00:39 do dia
        seguinte ao pregão vale, sem exigir hora mínima (regressão 05/12)."""
        class Aba:
            def __init__(self, carimbos, coluna):
                self.linhas = [["Ticker"]] + [
                    ["PETR4"] + [""] * (coluna - 1) + [valor] for valor in carimbos
                ]

            def get_all_values(self):
                return self.linhas

        class Planilha:
            def worksheet(self, nome):
                coluna = 32 if nome == "BD_Acoes" else 17
                return Aba(["OK 05/12 00:39", "OK 05/12 00:47"], coluna)

        # Pregão de sexta 04/12, execução na madrugada de sábado 05/12.
        validar_frescor_planilha(Planilha(), date(2026, 12, 4), date(2026, 12, 5))

    def test_sabado_apos_pregao_de_sexta_persiste_fechamento_de_sexta(self):
        """Regressão da run 47474420152 (05/12): cron de sexta 19:15 atrasado
        para sábado 00:39 não pode falhar — o EOD de sexta deve ser gravado."""
        sabado = datetime(2026, 12, 5, 0, 39, tzinfo=ZoneInfo("America/Sao_Paulo"))
        sexta = date(2026, 12, 4)
        validacoes = []
        snapshots = []
        datas_indices = []
        auditorias = []
        resultado = executar(
            sabado,
            buscar_indices=lambda: [vela("Ibovespa", sexta),
                                    vela("IFIX", sexta)],
            abrir_planilha=lambda: "planilha",
            validar_planilha=lambda *args: validacoes.append(args),
            salvar_snapshots=lambda planilha, data: snapshots.append(data) or {
                "acoes_gravadas": 97, "fiis_gravados": 34
            },
            salvar_indices=lambda registros, data: datas_indices.append(
                (registros[0]["indice"], data)
            ),
            # Cobertura incompleta na checagem inicial (EOD de sexta
            # ainda não persistido) e completa depois de gravar.
            auditar_cobertura=lambda data: auditorias.append(data) or (
                {"completa": False,
                 "faltantes": {"acoes": ["PETR4"], "fiis": []},
                 "faltantes_sem_cotacao_na_data": {"acoes": [], "fiis": []}}
                if len(auditorias) == 1 else {"completa": True}
            ),
        )
        self.assertEqual(resultado["status"], "gravado")
        self.assertEqual(resultado["data_referencia"], "2026-12-04")
        # A validação usa a data do pregão, com a madrugada seguinte no limite.
        self.assertEqual(validacoes, [("planilha", sexta, date(2026, 12, 5))])
        # Os snapshots são ancorados no pregão (20h de sexta), dentro da
        # janela de pós-fechamento, e não no sábado de madrugada.
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].date(), sexta)
        self.assertEqual(snapshots[0].hour, 20)
        self.assertEqual(datas_indices, [("IFIX", sexta), ("Ibovespa", sexta)])
        self.assertEqual(auditorias, [sexta, sexta])

    def test_vela_antiga_demais_nao_grava(self):
        velha = date(2026, 11, 6)  # 10 dias antes de AGORA (16/11)
        resultado = executar(
            AGORA,
            buscar_indices=lambda: [vela("Ibovespa", velha), vela("IFIX", velha)],
            abrir_planilha=lambda: self.fail("Não deve abrir Sheets"),
            salvar_snapshots=lambda *_: self.fail("Não deve persistir"),
        )
        self.assertEqual(resultado["status"], "sem_pregao_confirmado")

    def test_feriado_com_eod_ja_persistido_sai_limpo_sem_aviso(self):
        # Regressão 01/01/2027 00:54 e 19:29: feriado, referência no
        # pregão de 30/12 já persistido, mas a validação de frescor da
        # planilha falhava e disparava "EOD não persistido" no Telegram.
        feriado = datetime(2027, 1, 1, 19, 29,
                           tzinfo=ZoneInfo("America/Sao_Paulo"))
        ultimo_pregao = date(2026, 12, 30)
        resultado = executar(
            feriado,
            buscar_indices=lambda: [vela("Ibovespa", ultimo_pregao),
                                    vela("IFIX", ultimo_pregao)],
            abrir_planilha=lambda: self.fail("Não deve abrir Sheets"),
            salvar_snapshots=lambda *_: self.fail("Não deve persistir"),
            salvar_indices=lambda *_: self.fail("Não deve persistir"),
            auditar_cobertura=lambda *_: {"completa": True},
        )
        self.assertEqual(resultado["status"], "sem_pregao_novo")
        self.assertEqual(resultado["data_referencia"], "2026-12-30")
        self.assertEqual(codigo_saida(resultado, feriado), 0)

    def test_feriado_com_faltante_real_nao_e_mascarado(self):
        # Sem pregão hoje, mas snapshot do último pregão faltando de
        # verdade: o caminho normal roda e a falha continua visível.
        feriado = datetime(2027, 1, 1, 19, 29,
                           tzinfo=ZoneInfo("America/Sao_Paulo"))
        ultimo_pregao = date(2026, 12, 30)

        def validar_falha(*_):
            raise RuntimeError("BD_Acoes: somente 0/118 ativos com "
                               "atualização intradiária; snapshot omitido")

        with self.assertRaisesRegex(RuntimeError, "atualização intradiária"):
            executar(
                feriado,
                buscar_indices=lambda: [vela("Ibovespa", ultimo_pregao),
                                        vela("IFIX", ultimo_pregao)],
                abrir_planilha=lambda: "planilha",
                validar_planilha=validar_falha,
                auditar_cobertura=lambda *_: {
                    "completa": False,
                    "faltantes": {"acoes": ["PETR4"], "fiis": []},
                    "faltantes_sem_cotacao_na_data": {
                        "acoes": [], "fiis": []},
                },
            )

    def test_dia_de_pregao_sem_fechamento_continua_falha(self):
        resultado = {"status": "sem_pregao_confirmado"}
        self.assertEqual(codigo_saida(resultado, AGORA), 1)

    def test_indice_ausente_interrompe_sem_snapshot(self):
        with self.assertRaisesRegex(RuntimeError, "incompleto"):
            executar(AGORA, buscar_indices=lambda: [
                vela("Ibovespa", AGORA.date())
            ], abrir_planilha=lambda: self.fail("Não deve abrir Sheets"))


if __name__ == "__main__":
    unittest.main()

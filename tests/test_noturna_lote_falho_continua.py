"""Um lote lento/FALHOU não pode matar o resto da atualização noturna.

Reproduz o defeito provado na rodada manual de 17/12/2026 (run
49966668604): lotes SUCESSO_TOTAL, um lote FALHOU no meio (orçamento de
540s estourado na preparação) e, antes da correção, o ``bash -e`` abortava
o step — ciclos restantes, auditoria de cobertura, taxonomia, EOD e
ETFs/BDRs eram pulados.
"""
import unittest
from pathlib import Path

from scripts.executar_ciclos_noturna import executar_ciclos

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOW = RAIZ / ".github" / "workflows" / "atualizacao-noturna.yml"


def lote_simulado(status_por_ciclo, codigos=None, registrar=True):
    """Fake do atualizador_ciclico: grava status=... e devolve o exit code."""
    chamadas = []
    codigos = codigos or {}

    def executar(ciclo, arquivo_resultados):
        chamadas.append(ciclo)
        if registrar:
            with open(arquivo_resultados, "a", encoding="utf-8") as arquivo:
                arquivo.write(f"status={status_por_ciclo[ciclo]}\n")
        padrao = 1 if status_por_ciclo[ciclo] == "FALHOU" else 0
        return codigos.get(ciclo, padrao)

    return chamadas, executar


class TestCiclosContinuamAposLoteFalho(unittest.TestCase):
    def test_lote_falhou_no_meio_nao_aborta_ciclos_seguintes(self):
        # Mesmo desenho da rodada de 17/12: sucesso, FALHOU, sucesso...
        status = {
            1: "SUCESSO_TOTAL", 2: "SUCESSO_TOTAL", 3: "FALHOU",
            4: "SUCESSO_TOTAL", 5: "SUCESSO_TOTAL",
        }
        chamadas, executar = lote_simulado(status)
        desfecho = executar_ciclos(5, 20, executar_lote=executar)

        self.assertEqual(chamadas, [1, 2, 3, 4, 5])
        self.assertEqual(desfecho["status"], "parcial")
        self.assertEqual(desfecho["ciclos_falhos"], "3")
        self.assertIn("3", desfecho["falhas"])

    def test_lote_que_crasha_sem_registrar_status_conta_como_falhou_e_continua(self):
        chamadas = []

        def executar(ciclo, arquivo_resultados):
            chamadas.append(ciclo)
            if ciclo == 2:
                raise RuntimeError("preparacao lenta estourou o orcamento")
            with open(arquivo_resultados, "a", encoding="utf-8") as arquivo:
                arquivo.write("status=SUCESSO_TOTAL\n")
            return 0

        desfecho = executar_ciclos(3, 20, executar_lote=executar)
        self.assertEqual(chamadas, [1, 2, 3])
        self.assertEqual(desfecho["status"], "parcial")
        self.assertEqual(desfecho["ciclos_falhos"], "2")

    def test_todos_os_lotes_falhos_e_falha_integral_nao_parcial(self):
        status = {1: "FALHOU", 2: "FALHOU"}
        chamadas, executar = lote_simulado(status)
        desfecho = executar_ciclos(2, 20, executar_lote=executar)
        self.assertEqual(chamadas, [1, 2])
        self.assertEqual(desfecho["status"], "falhou")

    def test_parcial_continua_parcial_e_sucesso_total_continua_ok(self):
        _, executar = lote_simulado({1: "PARCIAL", 2: "SUCESSO_TOTAL"})
        self.assertEqual(
            executar_ciclos(2, 20, executar_lote=executar)["status"], "parcial"
        )
        _, executar = lote_simulado({1: "SUCESSO_TOTAL", 2: "SUCESSO_TOTAL"})
        desfecho = executar_ciclos(2, 20, executar_lote=executar)
        self.assertEqual(desfecho["status"], "ok")
        self.assertEqual(desfecho["falhas"], "")


class TestWorkflowNoturnaNaoRefemDoLote(unittest.TestCase):
    """Auditoria/taxonomia/EOD/ETFs rodam mesmo com lote parcial ou falho."""

    @classmethod
    def setUpClass(cls):
        cls.texto = WORKFLOW.read_text(encoding="utf-8")

    def trecho(self, inicio, fim=None):
        comeco = self.texto.index(inicio)
        if fim is None:
            return self.texto[comeco:]
        return self.texto[comeco:self.texto.index(fim, comeco)]

    def test_loop_de_lotes_usa_executor_que_continua_apos_falha(self):
        trecho = self.trecho("- name: Atualizar ações e FIIs",
                              "- name: Auditar cobertura")
        self.assertIn("scripts.executar_ciclos_noturna", trecho)
        # Auditoria/taxonomia não moram mais dentro do step dos lotes.
        self.assertNotIn("auditar_cobertura_noturna", trecho)
        self.assertNotIn("corrigir_taxonomia_fiis", trecho)

    def test_auditoria_e_taxonomia_em_step_proprio_com_always(self):
        trecho = self.trecho("- name: Auditar cobertura",
                              "- name: Persistir fechamento EOD")
        self.assertIn("if: always() && !cancelled()", trecho)
        self.assertIn("steps.planejar.outcome == 'success'", trecho)
        self.assertIn("scripts.auditar_cobertura_noturna", trecho)
        self.assertIn("scripts.corrigir_taxonomia_fiis", trecho)
        # Taxonomia roda mesmo se a auditoria falhar (cobertura incompleta
        # é o esperado quando um lote falhou): sem `&&` entre os dois.
        self.assertNotIn("auditar_cobertura_noturna --max-atraso-dias 1 &&", trecho)

    def test_eod_e_etfs_bdrs_nao_bloqueados_por_lote_falho(self):
        eod = self.trecho("- name: Persistir fechamento EOD",
                          "- name: Notificar EOD não persistido")
        self.assertIn("if: always() && !cancelled()", eod)
        self.assertIn("continue-on-error: true", eod)

        etfs = self.trecho("- name: Atualizar ETFs e BDRs",
                           "- name: Notificar conclusão parcial")
        self.assertIn("if: always() && !cancelled()", etfs)
        self.assertIn("--tipo ETF", etfs)
        self.assertIn("--tipo BDR", etfs)

    def test_aviso_honesto_parcial_e_falha_quando_nenhum_lote_avanca(self):
        parcial = self.trecho("- name: Notificar conclusão parcial",
                              "- name: Espelhar quantidades")
        self.assertIn("steps.atualizacao.outputs.status == 'parcial'", parcial)
        self.assertIn("FALHA_PARCIAL: 'true'", parcial)

        # Nenhum lote avançando: job falha visível, mas só depois de
        # auditoria/taxonomia/EOD/ETFs (step fica no fim do job).
        falhou = self.trecho("- name: Falhar se nenhum lote avançou",
                             "- name: Notificar falha integral")
        self.assertIn("steps.atualizacao.outputs.status == 'falhou'", falhou)
        self.assertIn("exit 1", falhou)
        self.assertLess(
            self.texto.index("- name: Atualizar ETFs e BDRs"),
            self.texto.index("- name: Falhar se nenhum lote avançou"),
        )


if __name__ == "__main__":
    unittest.main()

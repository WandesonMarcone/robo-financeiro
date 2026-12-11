"""Itens 41/42: nenhum alarme pode depender do Render acordado.

O plano Free dorme apos 15 min sem trafego; alarmes no APScheduler
interno nao tocavam (retry das 07:30 nunca rodou). Todo trabalho
agendado roda via cron-job.org -> GitHub Actions. Estes testes travam
a regressao: main.py sem agendador interno e as duas rotinas que so
existiam la (alimentar_ia, auditar_drive) com workflow proprio.
"""
import pathlib
import types
import unittest

from scripts import manutencao_documental

RAIZ = pathlib.Path(__file__).resolve().parents[1]


class TesteSemAgendadorInterno(unittest.TestCase):
    def test_main_nao_registra_jobs_internos(self):
        codigo = (RAIZ / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("apscheduler", codigo.lower())
        self.assertNotIn("BackgroundScheduler", codigo)
        self.assertNotIn("registrar_jobs", codigo)
        self.assertNotIn("iniciar_agendador", codigo)

    def test_workflow_manutencao_cobre_as_duas_rotinas(self):
        workflow = (
            RAIZ / ".github" / "workflows" / "manutencao-documental.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch", workflow)
        self.assertIn("--tarefa alimentar-ia", workflow)
        self.assertIn("--tarefa auditar-drive", workflow)
        # Backup de schedule nos horarios historicos (Brasilia = UTC-3).
        self.assertIn("'0 13 * * 1-5'", workflow)  # seg-sex 10:00 BRT
        self.assertIn("'0 12 * * 6'", workflow)  # sab 09:00 BRT


class TesteManutencaoDocumental(unittest.TestCase):
    def test_executar_chama_a_rotina_certa(self):
        chamadas = []
        falso = types.SimpleNamespace(
            alimentar_ia=lambda: chamadas.append("alimentar_ia") or {"lidos": 1},
            auditar_drive=lambda: chamadas.append("auditar_drive") or {"examinados": 2},
        )
        self.assertEqual(
            manutencao_documental.executar("alimentar-ia", orquestrador=falso),
            {"lidos": 1},
        )
        self.assertEqual(
            manutencao_documental.executar("auditar-drive", orquestrador=falso),
            {"examinados": 2},
        )
        self.assertEqual(chamadas, ["alimentar_ia", "auditar_drive"])

    def test_tarefa_desconhecida_falha(self):
        with self.assertRaises(ValueError):
            manutencao_documental.executar("outra", orquestrador=types.SimpleNamespace())


if __name__ == "__main__":
    unittest.main()

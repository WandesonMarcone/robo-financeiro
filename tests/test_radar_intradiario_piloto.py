"""Regressões do cron temporário de sombra e smoke documental."""
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from scripts.radar_intradiario_smoke import executar_smoke, main, janela_autorizada, REFERENCIA

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOW = RAIZ / ".github/workflows/radar-intradiario.yml"
BRT = ZoneInfo("America/Sao_Paulo")
AGORA = datetime(2027, 1, 4, 10, 25, tzinfo=BRT)


class WorkflowSombra20270104(TestCase):
    def setUp(self):
        self.normal, self.piloto = WORKFLOW.read_text(encoding="utf-8").split("\n  sombra_20270104:\n")
        self.guard = self.piloto.split("      - uses: actions/checkout", 1)[0]

    def test_job_normal_nao_aceita_cron_especial_e_tem_gates_anteriores(self):
        self.assertIn("github.event.schedule == '15,45 13-19 * * 1-5' && vars.RADAR_INTRADIARIO_ENABLED == '1'", self.normal)
        self.assertIn('if [ "$RADAR_INTRADIARIO_ENABLED" = "1" ] && [ "$RADAR_INTRADIARIO_LIVE" = "1" ]; then', self.normal)
        for cron in ("15 13 4 1 *", "45 13 4 1 *", "15,45 14-19 4 1 *"):
            self.assertIn(f"- cron: '{cron}'", self.normal)
            self.assertIn(f"github.event.schedule == '{cron}'", self.piloto)
        self.assertIn("github.run_attempt == '1'", self.piloto)
        self.assertIn("'radar-intradiario-piloto-20270104' || 'radar-intradiario'", self.normal)
        self.assertNotIn("workflow_dispatch", self.piloto)

    def test_guarda_precede_todos_os_steps_com_checkout_dependencias_e_segredos(self):
        self.assertNotIn("secrets.", self.guard)
        self.assertNotIn("actions/", self.guard)
        steps = re.split(r"(?m)^      - ", self.piloto)[2:]
        self.assertEqual(len(steps), 5)  # checkout, setup, deps, quote, smoke
        for step in steps:
            self.assertIn("steps.janela.outputs.rodar == '1'", step)
        self.assertNotIn("secrets.TELEGRAM", self.piloto)
        self.assertNotIn("--live", self.piloto)
        self.assertNotIn("vars.", self.piloto)
        self.assertEqual(self.piloto.count("RADAR_INTRADIARIO_LIVE: '0'"), 2)
        self.assertEqual(self.piloto.count("RADAR_INTRADIARIO_ENABLED: '0'"), 2)
        self.assertIn("RADAR_INTRADIARIO_TICKERS: 'FII:TRXF11'", self.piloto)
        self.assertIn("RADAR_INTRADIARIO_LIMITE: '7.00'", self.piloto)
        smoke = steps[-1]
        self.assertIn("!cancelled()", smoke)
        self.assertIn("steps.deps.outcome == 'success'", smoke)
        self.assertIn("github.event.schedule == '15 13 4 1 *'", smoke)
        self.assertTrue(smoke.rstrip().endswith("run: python -m scripts.radar_intradiario_smoke"))

    def test_guarda_bash_exata_data_hora_e_fuso(self):
        script = textwrap.dedent(self.guard.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as local:
            fake_date = Path(local) / "date"
            fake_date.write_text('#!/bin/sh\n[ "$TZ" = "America/Sao_Paulo" ] || exit 9\nprintf "%s\\n" "$DATA_SIMULADA"\n')
            fake_date.chmod(0o755)
            output = Path(local) / "output"
            for data, esperado in (
                ("2027-01-04 1015", "1"), ("2027-01-04 1654", "1"),
                ("2027-01-04 1014", "0"), ("2027-01-04 1655", "0"),
                ("2028-01-04 1015", "0"), ("2027-01-05 1025", "0"),
                ("2027-01-04 10", "0"),
            ):
                with self.subTest(data=data):
                    output.write_text("")
                    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script],
                                   env={"PATH": local + os.pathsep + os.defpath,
                                        "DATA_SIMULADA": data, "GITHUB_OUTPUT": str(output)},
                                   check=True, capture_output=True, text=True)
                    self.assertEqual(output.read_text().strip(), f"rodar={esperado}")


class SmokeDocumental20270104(TestCase):
    def setUp(self):
        self.contexto = {
            "status": "ENCONTRADO", "busca_completa": True,
            "documentos": [{
                "id_origem": "1423398", "status_evidencia": "TRECHO_MATERIAL",
                "status_drive": "EXISTE_LIDO", "trecho": "texto privado oculto",
                "url_drive": "https://drive.google.com/file/d/privado/view",
            }],
            "avisos": ["não é causa exclusiva; texto privado oculto"],
        }
        self.buscar = Mock(return_value=SimpleNamespace(para_dict=lambda: self.contexto))
        self.factory = Mock()

    def test_smoke_usa_corte_historico_e_so_publica_contagens(self):
        resumo = executar_smoke(agora=AGORA, session_factory=self.factory, buscar=self.buscar)
        self.buscar.assert_called_once_with("TRXF11", "FII", REFERENCIA, session_factory=self.factory)
        self.assertEqual(resumo["status"], "OK")
        self.assertEqual(resumo["modo"], "SMOKE_DOCUMENTAL_RETROSPECTIVO")
        self.assertTrue(resumo["protocolo_com_trecho_material"])
        self.assertTrue(resumo["protocolo_drive_verificado"])
        self.assertTrue(resumo["protocolo_drive_lido"])
        self.assertNotIn("privado", json.dumps(resumo))
        self.assertNotIn("drive.google.com", json.dumps(resumo))

    def test_outro_protocolo_nao_substitui_o_esperado(self):
        self.contexto["documentos"][0]["id_origem"] = "1424124"
        resumo = executar_smoke(agora=AGORA, session_factory=self.factory, buscar=self.buscar)
        self.assertFalse(resumo["protocolo_encontrado"])
        self.assertFalse(resumo["protocolo_drive_verificado"])
        self.assertEqual(resumo["status"], "PARCIAL_DOCUMENTAL")

    def test_drive_ou_consulta_inconclusiva_nao_conta_como_ok(self):
        self.contexto["documentos"][0]["status_drive"] = "EXISTE_NAO_LIDO"
        resumo = executar_smoke(agora=AGORA, session_factory=self.factory, buscar=self.buscar)
        self.assertTrue(resumo["protocolo_drive_verificado"])
        self.assertFalse(resumo["protocolo_drive_lido"])
        self.assertEqual(resumo["status"], "PARCIAL_DOCUMENTAL")
        self.contexto["documentos"][0]["status_drive"] = "INCONCLUSIVO"
        self.contexto["busca_completa"] = False
        self.assertEqual(executar_smoke(agora=AGORA, session_factory=self.factory, buscar=self.buscar)["status"],
                         "PARCIAL_DOCUMENTAL")

    def test_fora_piloto_nao_busca_nem_abre_banco(self):
        for agora in (AGORA.replace(year=2028), AGORA.replace(day=5),
                      AGORA.replace(hour=16, minute=55), AGORA.replace(tzinfo=None)):
            self.assertFalse(janela_autorizada(agora))
            self.assertEqual(executar_smoke(agora=agora, session_factory=self.factory, buscar=self.buscar)["status"], "FORA_PILOTO")
            with patch("scripts.radar_intradiario_smoke._session_factory") as abrir, redirect_stdout(io.StringIO()):
                self.assertEqual(main(relogio=lambda: agora), 0)
                abrir.assert_not_called()
        self.buscar.assert_not_called()

    def test_cli_sessao_read_only_e_erro_sem_dado_privado(self):
        with patch("scripts.radar_intradiario_smoke._session_factory", return_value=self.factory) as abrir, patch(
                "scripts.radar_intradiario_smoke.executar_smoke", return_value={"status": "OK"}) as rodar, redirect_stdout(io.StringIO()):
            self.assertEqual(main(relogio=lambda: AGORA), 0)
            abrir.assert_called_once_with(False)
            rodar.assert_called_once_with(agora=AGORA, session_factory=self.factory)
        with patch("scripts.radar_intradiario_smoke._session_factory", side_effect=RuntimeError("segredo")), redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(main(relogio=lambda: AGORA), 1)
            self.assertIn("PARCIAL_DOCUMENTAL", saida.getvalue())
            self.assertNotIn("segredo", saida.getvalue())

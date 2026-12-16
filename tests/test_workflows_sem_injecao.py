"""Inputs de workflow_dispatch nunca entram direto no script do executor.

Interpolar ``${{ inputs.* }}`` dentro de ``run:`` e injecao de shell
classica: o valor e substituido no texto do script antes de o bash rodar,
entao um input como ``$(comando)`` ou ``"; comando #`` executaria no
runner com os secrets do job. O caminho seguro e passar o input por
``env:`` (o bash recebe como variavel, sem reavaliar) e validar o formato
antes de usar como argumento.

Este teste varre todos os workflows e falha se algum input voltar a
aparecer fora de ``env:``/``if:``.
"""
import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOWS = RAIZ / ".github" / "workflows"

# Linha segura: atribuicao de env (NOME: ${{ inputs.x }}) ou condicao if:.
LINHA_SEGURA = re.compile(r"^\s+([A-Z][A-Z0-9_]*|if):.*\$\{\{\s*inputs\.")


class TestWorkflowsSemInjecao(unittest.TestCase):
    def test_input_so_por_env_ou_if(self):
        infratores = []
        for caminho in sorted(WORKFLOWS.glob("*.yml")):
            for numero, linha in enumerate(
                caminho.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if "${{ inputs." in linha or "${{inputs." in linha:
                    if not LINHA_SEGURA.match(linha):
                        infratores.append(
                            f"{caminho.name}:{numero}: {linha.strip()}"
                        )
        self.assertEqual(
            infratores,
            [],
            "input interpolado fora de env:/if: (risco de injecao de shell):\n"
            + "\n".join(infratores),
        )

    def test_inputs_livres_tem_validacao_de_formato(self):
        esperados = {
            "atualizacao-isolada.yml": "TICKER_ISOLADO",
            "atualizacao-noturna.yml": "LIMITE_TOTAL",
            "coletar-proventos.yml": "LIMITE_POR_CLASSE",
            "mercado-amplo-eod.yml": "DATA_PREGAO",
            "backfill-logos.yml": "LIMITE",
        }
        for nome, variavel in esperados.items():
            texto = (WORKFLOWS / nome).read_text(encoding="utf-8")
            self.assertIn(f"${variavel}", texto, nome)
            self.assertIn("=~ ^", texto, f"{nome}: sem validacao por regex")


if __name__ == "__main__":
    unittest.main()

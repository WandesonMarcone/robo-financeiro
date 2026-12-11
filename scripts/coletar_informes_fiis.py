"""Coleta mensal de informes de FIIs da CVM (informe mensal -> dados_financeiros_fiis).

Uso: python -m scripts.coletar_informes_fiis [--ano 2026]
Disparado pelo workflow .github/workflows/coleta-informes-fiis.yml (dia 13,
09:00 BRT) e manualmente (workflow_dispatch). Sai com código 1 quando a
coleta falha (arquivo indisponível/inválido ou erro de processamento).
"""

import argparse
import sys

from pipeline_dados.coletor_fiis import processar_informes_fiis_cvm


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ano", type=int, default=None)
    args = parser.parse_args()
    resultado = processar_informes_fiis_cvm(ano=args.ano)
    print(resultado.mensagem_telegram())
    if resultado.status in ("arquivo_indisponivel", "arquivo_invalido", "erro"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Executa os lotes da atualização noturna sem um lote matar os demais.

Na rodada manual de 17/12/2026 (run 49966668604), cinco lotes fecharam
SUCESSO_TOTAL e o sexto estourou o orçamento de 540s ainda na preparação
(lentidão externa de Sheets/Neon/Fundamentus), terminando FALHOU. Como o
``atualizador_ciclico.py`` levanta ``SystemExit`` nesse caso e o loop vivia
num ``run:`` com ``bash -e``, o step abortou: os ciclos 7-8, a auditoria de
cobertura, a correção de taxonomia, o EOD e ETFs/BDRs foram pulados.

Este executor roda ciclo a ciclo, registra o resultado de cada um e sempre
continua para o próximo. Ele devolve o desfecho agregado por
``--github-output`` (``status=ok|parcial|falhou``) e sai com código 0 mesmo
no parcial/falhou: quem decide a cor final do job é o workflow, depois que
auditoria, taxonomia, EOD e ETFs/BDRs já tiveram a chance de rodar
(parcial = aviso + Telegram, no desenho atual; nenhum lote avançando =
step final de falha). Erro de uso/configuração continua saindo nonzero.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _status_registrados(arquivo_resultados: Path) -> list[str]:
    if not arquivo_resultados.exists():
        return []
    status = []
    for linha in arquivo_resultados.read_text(encoding="utf-8").splitlines():
        if linha.startswith("status="):
            status.append(linha.split("=", 1)[1].strip().upper())
    return status


def _executar_lote_padrao(limite_total: int, arquivo_resultados: Path) -> int:
    resultado = subprocess.run(
        [
            sys.executable,
            "atualizador_ciclico.py",
            "--limite-total", str(limite_total),
            "--orcamento-segundos", "540",
            "--pausa-segundos", "2",
            "--arquivo-resultado", str(arquivo_resultados),
        ],
        check=False,
    )
    return resultado.returncode


def executar_ciclos(ciclos: int, limite_total: int, *, executar_lote=None) -> dict:
    """Roda todos os ciclos; falha de um lote nunca interrompe os seguintes.

    ``executar_lote(ciclo, arquivo_resultados)`` devolve o código de saída do
    lote e pode anexar ``status=...`` ao arquivo, como faz o
    ``atualizador_ciclico.py``. Injetável para teste sem rede/planilha.
    """
    if not 1 <= ciclos <= 100:
        raise ValueError("ciclos_invalido")
    if not 1 <= limite_total <= 30:
        raise ValueError("limite_total_invalido")
    if executar_lote is None:
        def executar_lote(ciclo, arquivo_resultados):  # noqa: ARG001
            return _executar_lote_padrao(limite_total, arquivo_resultados)

    resultados: list[dict] = []
    with tempfile.TemporaryDirectory() as diretorio:
        arquivo_resultados = Path(diretorio) / "resultados.txt"
        arquivo_resultados.touch()
        for ciclo in range(1, ciclos + 1):
            antes = len(_status_registrados(arquivo_resultados))
            print(f"Ciclo {ciclo}/{ciclos}: iniciando lote.", flush=True)
            try:
                codigo = int(executar_lote(ciclo, arquivo_resultados))
            except Exception as exc:  # lote que nem conseguiu registrar status
                codigo = 1
                print(f"::warning::Ciclo {ciclo}/{ciclos} levantou {type(exc).__name__}.")
            registrados = _status_registrados(arquivo_resultados)
            if len(registrados) > antes:
                status = registrados[-1]
            else:
                # Crash antes de gravar o status (ex.: preparação lenta/erro de
                # fonte): conta como FALHOU, nunca como sucesso silencioso.
                status = "FALHOU" if codigo != 0 else "PARCIAL"
                with arquivo_resultados.open("a", encoding="utf-8") as arquivo:
                    arquivo.write(f"status={status}\n")
            if codigo != 0 and status == "SUCESSO_TOTAL":
                # Processo falhou depois de registrar sucesso: não mascarar.
                status = "PARCIAL"
            resultados.append({"ciclo": ciclo, "status": status, "codigo": codigo})
            if status != "SUCESSO_TOTAL" or codigo != 0:
                print(
                    f"::warning::Ciclo {ciclo}/{ciclos} terminou {status} "
                    f"(exit {codigo}); os ciclos restantes continuam."
                )
            else:
                print(f"Ciclo {ciclo}/{ciclos}: SUCESSO_TOTAL.")

    falhos = [item["ciclo"] for item in resultados if item["status"] == "FALHOU"]
    parciais = [item["ciclo"] for item in resultados if item["status"] == "PARCIAL"]
    if len(falhos) == ciclos:
        status_geral = "falhou"
    elif falhos or parciais:
        status_geral = "parcial"
    else:
        status_geral = "ok"

    partes = []
    if falhos:
        partes.append(
            f"lote(s) {', '.join(str(ciclo) for ciclo in falhos)} de {ciclos} "
            "falhou(aram) (FALHOU) e os demais ciclos continuaram"
        )
    if parciais:
        partes.append(
            f"lote(s) {', '.join(str(ciclo) for ciclo in parciais)} de {ciclos} "
            "com cobertura parcial (PARCIAL)"
        )
    return {
        "status": status_geral,
        "falhas": "; ".join(partes),
        "ciclos": ciclos,
        "ciclos_falhos": ",".join(str(ciclo) for ciclo in falhos),
        "ciclos_parciais": ",".join(str(ciclo) for ciclo in parciais),
        "resultados": resultados,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ciclos", type=int, required=True)
    parser.add_argument("--limite-total", type=int, required=True)
    parser.add_argument("--github-output", default="")
    args = parser.parse_args()

    desfecho = executar_ciclos(args.ciclos, args.limite_total)
    print(
        f"Atualização noturna: status={desfecho['status']}; "
        f"ciclos={desfecho['ciclos']}; falhos={desfecho['ciclos_falhos'] or '-'}; "
        f"parciais={desfecho['ciclos_parciais'] or '-'}."
    )
    if desfecho["status"] != "ok":
        print(f"::warning::Rodada {desfecho['status']}: {desfecho['falhas']}.")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as arquivo:
            arquivo.write(f"status={desfecho['status']}\n")
            arquivo.write(f"falhas={desfecho['falhas']}\n")
            arquivo.write(f"ciclos_falhos={desfecho['ciclos_falhos']}\n")
            arquivo.write(f"ciclos_parciais={desfecho['ciclos_parciais']}\n")
    resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo:
        simbolo = "✅" if desfecho["status"] == "ok" else "⚠️"
        with open(resumo, "a", encoding="utf-8") as arquivo:
            arquivo.write(
                f"\n{simbolo} Lotes da noturna: **{desfecho['status'].upper()}** "
                f"({desfecho['ciclos']} ciclo(s)"
                + (f"; {desfecho['falhas']}" if desfecho["falhas"] else "")
                + ").\n"
            )
    # Código 0 mesmo em parcial/falhou de propósito: auditoria, taxonomia,
    # EOD e ETFs/BDRs rodam nos steps seguintes (always()) e o workflow
    # falha o job no fim se nenhum lote tiver avançado.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

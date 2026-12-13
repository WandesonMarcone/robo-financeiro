"""Executa a coleta isolada ou em lotes controlados de fundamentos."""
import argparse
import json
from pathlib import Path

from services.fundamentos_valuation import coletar_fundamentos_valuation


def executar_fila_em_lotes(limite, lotes, somente_novos_e_falhas=False):
    from services.fila_fundamentos_acoes import executar_fila

    agregado = {
        "universo": 0,
        "lotes_executados": 0,
        "selecionados": [],
        "processados": [],
        "falhas": [],
        "sucessos": 0,
        "progresso": {},
    }
    for numero in range(1, lotes + 1):
        resultado = executar_fila(
            limite=limite, somente_novos_e_falhas=somente_novos_e_falhas)
        agregado["lotes_executados"] = numero
        agregado["universo"] = max(agregado["universo"], int(resultado.get("universo") or 0))
        agregado["selecionados"].extend(resultado.get("selecionados") or [])
        agregado["processados"].extend(resultado.get("processados") or [])
        agregado["falhas"].extend(resultado.get("falhas") or [])
        agregado["sucessos"] += int(resultado.get("sucessos") or 0)
        agregado["progresso"] = resultado.get("progresso") or {}
        if not resultado.get("selecionados") or not resultado.get("sucessos"):
            break
    agregado["selecionados"] = list(dict.fromkeys(agregado["selecionados"]))
    agregado["falhas"] = list(dict.fromkeys(agregado["falhas"]))
    return agregado


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticker")
    parser.add_argument("--automatico", action="store_true")
    parser.add_argument(
        "--novos", action="store_true",
        help="Só inéditos e falhas vencidas (ação nova / segurança diária).",
    )
    parser.add_argument("--limite", type=int, default=10)
    parser.add_argument(
        "--lotes",
        type=int,
        default=1,
        help="Quantidade máxima de lotes automáticos nesta execução.",
    )
    parser.add_argument("--anos", type=int, default=5, choices=(3, 4, 5))
    args = parser.parse_args(argv)

    if args.automatico or args.novos:
        resultado = executar_fila_em_lotes(
            limite=max(1, min(args.limite, 10)),
            lotes=max(1, min(args.lotes, 12)),
            somente_novos_e_falhas=args.novos,
        )
        if not resultado.get("selecionados"):
            # Fila vazia (todos recentes / nenhuma ação nova) não é
            # indisponibilidade: sucesso silencioso em qualquer modo
            # automático, sem relatório (o passo de Telegram do workflow
            # nem dispara). Sem isto, o modo completo — trimestral e o
            # disparo por push — falhava com sucessos=0 mesmo sem nada
            # para coletar.
            print(json.dumps(
                {"selecionados": [], "sucessos": 0, "fila_vazia": True},
                ensure_ascii=False,
            ))
            raise SystemExit(0)
        Path("resultado-fundamentos.json").write_text(
            json.dumps(resultado, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        print(json.dumps(resultado, ensure_ascii=False, default=str))
        # Falhas por ativo ficam persistidas para a próxima rodada. Com
        # selecionados, sucessos=0 é indisponibilidade total de verdade e
        # continua failure; fila vazia já saiu como sucesso acima.
        if not resultado.get("sucessos"):
            raise SystemExit("fila_fundamentos_sem_sucessos")
        raise SystemExit(0)

    if not args.ticker:
        parser.error("informe --ticker ou --automatico")

    resultado = coletar_fundamentos_valuation(args.ticker, anos=args.anos)
    resumo = {
        "universo": 1,
        "processados": [{
            "ticker": args.ticker,
            "estado": "PARCIAL" if resultado.get("status") == "ok" else "FALHA",
            "detalhe": resultado,
        }],
        "falhas": [
            args.ticker
        ] if resultado.get("status") != "ok" or resultado.get("falhas") else [],
    }
    Path("resultado-fundamentos.json").write_text(
        json.dumps(resumo, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    print(json.dumps(resultado, ensure_ascii=False, default=str))
    if resultado.get("status") != "ok":
        raise SystemExit("coleta_fundamentos_sem_dados")


if __name__ == "__main__":
    main()

"""Manutencao documental agendada fora do Render (itens 41/42).

``alimentar_ia`` (extracao de texto RAG) e ``auditar_drive`` (duplicatas
e PDFs mortos) eram os dois unicos alarmes que so existiam no
APScheduler interno do Render -- que dorme no plano Free, entao nao
tocavam. Agora rodam pelo workflow ``manutencao-documental.yml``,
disparado pelo cron-job.org (schedule do YAML como backup), no mesmo
padrao dos demais trabalhos agendados.
"""
import argparse

TAREFAS = {
    "alimentar-ia": "alimentar_ia",
    "auditar-drive": "auditar_drive",
}


def executar(tarefa, orquestrador=None):
    if tarefa not in TAREFAS:
        raise ValueError(f"Tarefa desconhecida: {tarefa}")
    if orquestrador is None:
        from services import orquestrador as _orquestrador

        orquestrador = _orquestrador
    resultado = getattr(orquestrador, TAREFAS[tarefa])()
    print(f"{tarefa} concluida: {resultado}")
    return resultado


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tarefa", required=True, choices=sorted(TAREFAS))
    executar(parser.parse_args().tarefa)

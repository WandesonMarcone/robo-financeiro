"""Mede o intervalo entre protocolo oficial e criação no Drive, sem alterações."""
from datetime import timedelta
import json
from services.datas_documentais import BRASILIA, hoje


def medir(documento):
    entrega = documento.data_entrega
    criado = documento.drive_criado_em
    if not entrega or not criado or criado.utcoffset() is None:
        return {"faixa": "sem_dados"}
    local = criado.astimezone(BRASILIA)
    dias = (local.date() - entrega).days
    origem = documento.entregue_em
    horas = None
    if origem and origem.utcoffset() is not None:
        horas = (criado - origem).total_seconds() / 3600
    if dias < 0 or (horas is not None and horas < 0):
        faixa = "verificar_reuso_ou_datas"
    else:
        faixa = ("mesmo_dia", "dia_seguinte")[dias] if dias < 2 else "dois_ou_mais"
    return {"faixa": faixa, "entrega": entrega.isoformat(), "drive": local.isoformat(),
            "dias_corridos": dias, "horas": round(horas, 2) if horas is not None else None}


def main():
    from collections import Counter
    from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos as Doc
    from pipeline_dados.conexao import obter_session_factory
    inicio = hoje() - timedelta(days=29)
    with obter_session_factory()() as sessao:
        salvos = sessao.query(Doc).filter(Doc.status_processamento == "SALVO_DRIVE")
        sem_data = salvos.filter(Doc.data_entrega.is_(None)).count()
        pares = salvos.add_columns(Ativo.ticker).join(Ativo, Ativo.id == Doc.ativo_id).filter(
            Doc.data_entrega.between(inicio, hoje())).order_by(Doc.data_entrega.desc(), Doc.id)
        itens = [dict(medir(doc), ticker=ticker, documento=doc.id, tipo=doc.tipo_documento)
                 for doc, ticker in pares]
    print(json.dumps({"inicio": inicio.isoformat(), "salvos_sem_entrega_todo_historico": sem_data,
                      "totais": Counter(i["faixa"] for i in itens), "itens": itens}, ensure_ascii=False))


if __name__ == "__main__":
    main()

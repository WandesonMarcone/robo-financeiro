"""Projeção mínima para o editor. Somente leitura, sem disparo ou publicação."""
import json
from datetime import timedelta
from services.datas_documentais import hoje
from services.rad_cvm import chave_ipe, DOWNLOAD


def candidato(ticker, doc):
    fonte = None
    if doc.id_b3 and str(doc.id_b3).isdigit():
        fonte = "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=" + str(doc.id_b3)
    elif doc.url_origem:
        chave = chave_ipe(doc.url_origem)
        if chave:
            protocolo, seq, versao = chave
            fonte = (f"{DOWNLOAD}?Tela=ext&descTipo=IPE&CodigoInstituicao=1"
                     f"&numProtocolo={protocolo}&numSequencia={seq}&numVersao={versao}")
    if not fonte or not doc.data_entrega or doc.status_processamento != "SALVO_DRIVE":
        return None
    return {"ticker": ticker, "tipo": doc.tipo_documento,
            "competencia": doc.data_referencia.isoformat() if doc.data_referencia else None,
            "entrega": doc.data_entrega.isoformat(), "fonte": fonte,
            "status": "CONFERIR_DIVULGACAO_E_RETIFICACOES_NO_RI"}


# Pausa reversível apenas na exportação editorial. A coleta segue independente.
EXPORTACAO_EDITORIAL_PAUSADA = True


def main():
    if EXPORTACAO_EDITORIAL_PAUSADA:
        print(json.dumps({"data_consulta": hoje().isoformat(), "pautas": [],
                          "status": "PAUSADO_PARA_VALIDACAO_EDITORIAL"}, ensure_ascii=False))
        return

    from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos as Doc
    from pipeline_dados.conexao import obter_session_factory
    dia = hoje()
    with obter_session_factory()() as sessao:
        consulta = sessao.query(Ativo.ticker, Doc).join(Doc, Ativo.id == Doc.ativo_id).filter(
            Doc.status_processamento == "SALVO_DRIVE",
            Doc.data_entrega.between(dia - timedelta(days=6), dia),
        ).order_by(Doc.data_entrega.desc(), Doc.id.desc())
        pautas = [item for ticker, doc in consulta if (item := candidato(ticker, doc))]
    print(json.dumps({"data_consulta": dia.isoformat(), "pautas": pautas}, ensure_ascii=False))


if __name__ == "__main__":
    main()

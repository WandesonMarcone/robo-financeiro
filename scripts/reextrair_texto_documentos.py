"""Re-extrai o texto de gerenciais já guardados com texto incompleto.

Contexto (item 75, 09/12/2026): o gerencial de out/2026 do GARE11 TEM
WALT 8,77 anos, vacância 0,0% e 11 inquilinos numa tabela, mas o
``texto_extraido`` guardado tem só 14.129 caracteres — a camada de
texto do PDF perdeu as páginas de imagem e embaralhou a página de
visão geral. A extração por IA voltou CONCORDANTE com tudo nulo (o
nulo foi honesto: a IA se recusou a adivinhar).

Este script baixa o PDF do Drive e re-extrai o texto com o caminho
novo (camada de texto + OCR nas páginas de imagem + janelas por
palavra-chave). O texto guardado só é substituído quando o novo é
materialmente mais rico (ver ``texto_mais_rico``). Nesse caso a
extração gerencial antiga — feita sobre o texto incompleto — é
invalidada, para o backfill (``scripts/extrair_gerencial_fiis.py``)
poder reprocessar o documento: sem isso, o dedup pularia o doc porque
a extração anterior está CONCORDANTE.

Uso:
    python -m scripts.reextrair_texto_documentos --ticker GARE11
    python -m scripts.reextrair_texto_documentos --documento-id 1397612
    python -m scripts.reextrair_texto_documentos --limite 10 --dry-run

Sem --ticker nem --documento-id, processa gerenciais com texto
ausente ou curto (<= 12.000 caracteres), os mesmos que o
``alimentar_textos_pendentes`` cobre. Não faz chamadas de IA, não
escreve na planilha e não reenvia nada ao Drive.
"""
import argparse
import json

from sqlalchemy import func, or_

from atualizador_documentos import (
    TEXTO_MAX_CLASSIFICACAO,
    SessionDB,
    _ler_resumo_ia,
    _mesclar_resumo_ia,
    _obter_pdf_rag,
    _prioridade_rag,
    extrair_texto_rag,
)
from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos
from services.extracao_texto_pdf import texto_mais_rico


def _selecionar_documentos(session, ticker=None, documento_id=None, limite=10):
    consulta = session.query(DocumentosQualitativos).filter(
        DocumentosQualitativos.url_pdf != None,
        DocumentosQualitativos.tipo_documento.ilike("%gerencial%"),
    )
    if documento_id:
        consulta = consulta.filter(
            DocumentosQualitativos.id_b3 == str(documento_id)
        )
    elif ticker:
        consulta = consulta.join(
            Ativo, Ativo.id == DocumentosQualitativos.ativo_id
        ).filter(Ativo.ticker == str(ticker).strip().upper())
    else:
        consulta = consulta.filter(
            or_(
                DocumentosQualitativos.texto_extraido == None,
                DocumentosQualitativos.texto_extraido == "",
                func.length(DocumentosQualitativos.texto_extraido)
                <= TEXTO_MAX_CLASSIFICACAO,
            )
        )
    docs = consulta.all()
    docs.sort(key=_prioridade_rag)
    return docs[: int(limite)] if limite else docs


def _ticker_do_doc(session, doc):
    ativo = (
        session.query(Ativo).filter(Ativo.id == doc.ativo_id).first()
        if getattr(doc, "ativo_id", None)
        else None
    )
    return getattr(ativo, "ticker", None) or ""


def reextrair_documento(session, doc, dry_run=False):
    detalhe = {
        "ticker": _ticker_do_doc(session, doc),
        "documento_id_b3": str(getattr(doc, "id_b3", "") or ""),
        "tipo": str(getattr(doc, "tipo_documento", "") or ""),
    }
    try:
        pdf = _obter_pdf_rag(doc)
    except Exception as exc:  # noqa: BLE001 - resumo, não derruba o lote
        return {**detalhe, "status": "erro", "erro": type(exc).__name__}
    if not pdf:
        return {**detalhe, "status": "sem_pdf"}
    estatisticas = {}
    try:
        novo_texto = extrair_texto_rag(pdf, estatisticas=estatisticas)
    except Exception as exc:  # noqa: BLE001 - resumo, não derruba o lote
        return {**detalhe, "status": "erro", "erro": type(exc).__name__}
    antigo = (getattr(doc, "texto_extraido", None) or "").strip()
    novo = (novo_texto or "").strip()
    detalhe.update(
        {
            "texto_antigo_chars": len(antigo),
            "texto_novo_chars": len(novo),
            "paginas_ocr": int((estatisticas or {}).get("paginas_ocr") or 0),
            "ocr_disponivel": bool((estatisticas or {}).get("ocr_disponivel")),
        }
    )
    if not novo or not texto_mais_rico(novo, antigo):
        return {**detalhe, "status": "mantido"}
    if dry_run:
        return {**detalhe, "status": "atualizaria"}
    tinha_extracao = bool(
        _ler_resumo_ia(getattr(doc, "resumo_ia", None)).get(
            "extracao_gerencial_dados"
        )
    )
    doc.texto_extraido = novo
    doc.resumo_ia = _mesclar_resumo_ia(
        getattr(doc, "resumo_ia", None),
        remover=("extracao_gerencial_dados",),
    )
    session.commit()
    return {
        **detalhe,
        "status": "atualizado",
        "extracao_invalidada": tinha_extracao,
    }


def main(ticker=None, documento_id=None, limite=10, dry_run=False, session=None):
    session_propria = session is None
    session = session or SessionDB()
    resumo = {
        "processados": 0,
        "atualizados": 0,
        "mantidos": 0,
        "erros": 0,
        "detalhes": [],
    }
    try:
        docs = _selecionar_documentos(
            session, ticker=ticker, documento_id=documento_id, limite=limite
        )
        for doc in docs:
            try:
                resultado = reextrair_documento(session, doc, dry_run=dry_run)
            except Exception as exc:  # noqa: BLE001 - resumo, não derruba o lote
                session.rollback()
                resultado = {
                    "ticker": _ticker_do_doc(session, doc),
                    "documento_id_b3": str(getattr(doc, "id_b3", "") or ""),
                    "status": "erro",
                    "erro": type(exc).__name__,
                }
            resumo["processados"] += 1
            if resultado["status"] in ("atualizado", "atualizaria"):
                resumo["atualizados"] += 1
            elif resultado["status"] == "mantido":
                resumo["mantidos"] += 1
            else:
                resumo["erros"] += 1
            resumo["detalhes"].append(resultado)
        return resumo
    finally:
        if session_propria:
            session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Re-extrai o texto de gerenciais com texto incompleto."
    )
    parser.add_argument("--ticker", default=None)
    parser.add_argument("--documento-id", default=None)
    parser.add_argument("--limite", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            main(
                ticker=args.ticker,
                documento_id=args.documento_id,
                limite=args.limite,
                dry_run=args.dry_run,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )

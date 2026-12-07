"""Backfill da extração gerencial de FIIs (WALT, alavancagem, inquilinos, vacância).

Processa relatórios gerenciais já salvos no Neon (com texto extraído) que
ainda não tiveram extração estruturada — por exemplo, os gerenciais de
out/2026 dos 34 FIIs da planilha. A extração só acontece uma vez por
documento (dedup por ``id_b3``); documentos já processados são pulados.

Uso:
    python -m scripts.extrair_gerencial_fiis --ticker GGRC11
    python -m scripts.extrair_gerencial_fiis --documento-id 12345
    python -m scripts.extrair_gerencial_fiis --pendentes --limite 20
    python -m scripts.extrair_gerencial_fiis --pendentes --sem-planilha

Nunca escreve no Sheets/Neon de produção sem as credenciais configuradas
(GOOGLE_CREDS / DATABASE_URL); com ``--sem-planilha`` e ``--sem-neon`` a
extração roda só para revisão (o resultado fica em ``resumo_ia``).
"""
from __future__ import annotations

import argparse
import json

import config
from atualizador_documentos import (
    SessionDB,
    _mesclar_resumo_ia,
)
from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos
from services.extracao_gerencial_fiis import (
    STATUS_CONCORDANTE,
    STATUS_FUNDO_PAPEL,
    STATUS_JA_PROCESSADO,
    ja_tem_extracao,
    processar_extracao_gerencial,
    tipo_fundo_da_planilha,
)


def _abrir_planilha():
    from modules.utils import conectar_gspread

    return conectar_gspread().open_by_url(config.SPREADSHEET_URL)


def _selecionar_pendentes(session, ticker=None, documento_id=None, limite=20):
    consulta = (
        session.query(DocumentosQualitativos)
        .join(Ativo)
        .filter(DocumentosQualitativos.tipo_documento.ilike("%gerencial%"))
        .filter(DocumentosQualitativos.texto_extraido.isnot(None))
        .filter(DocumentosQualitativos.texto_extraido != "")
        .filter(DocumentosQualitativos.status_processamento == "SALVO_DRIVE")
    )
    if ticker:
        consulta = consulta.filter(Ativo.ticker == str(ticker).strip().upper())
    if documento_id is not None:
        consulta = consulta.filter(DocumentosQualitativos.id == documento_id)
    return consulta.order_by(DocumentosQualitativos.data_publicacao.desc()).limit(limite).all()


def executar(ticker=None, documento_id=None, limite=20, com_planilha=True, com_neon=True):
    session = SessionDB()
    planilha = None
    if com_planilha:
        planilha = _abrir_planilha()
    resumo = {"processados": 0, "gravados": 0, "divergentes": 0, "pulados": 0, "erros": 0, "papel_parcial": 0, "papel_alavancagem_extraida": 0, "itens": []}
    tipos_por_ticker = {}
    try:
        docs = _selecionar_pendentes(session, ticker, documento_id, limite)
        for doc in docs:
            ticker_doc = doc.ativo.ticker
            if ja_tem_extracao(doc.resumo_ia, doc.id_b3):
                resumo["pulados"] += 1
                resumo["itens"].append({"ticker": ticker_doc, "documento_id_b3": doc.id_b3, "status": STATUS_JA_PROCESSADO})
                continue
            # Trava de fundo de papel POR CAMPO na seleção: o tipo vem
            # da coluna B do BD_FIIs. Fundo de papel não é ignorado
            # inteiro: WALT/inquilinos/vacância são pulados sem IA e só
            # a alavancagem é extraída (a trava também existe dentro de
            # processar_extracao_gerencial, como rede de segurança); sem
            # planilha o tipo é desconhecido e extrai tudo normalmente
            # (fail-open).
            if ticker_doc not in tipos_por_ticker:
                tipos_por_ticker[ticker_doc] = (
                    tipo_fundo_da_planilha(planilha, ticker_doc)
                    if planilha is not None else None
                )
            try:
                resultado = processar_extracao_gerencial(
                    ticker_doc,
                    doc.texto_extraido or "",
                    doc.id_b3,
                    doc.tipo_documento,
                    url_pdf=doc.url_pdf,
                    planilha=planilha if com_planilha else None,
                    abrir_planilha=None,
                    session_factory=None if com_neon else _fabrica_nula(),
                    resumo_ia_existente=doc.resumo_ia,
                    tipo_fundo=tipos_por_ticker[ticker_doc],
                )
            except Exception as erro:  # noqa: BLE001 - segue para o próximo documento
                resumo["erros"] += 1
                resumo["itens"].append({"ticker": ticker_doc, "documento_id_b3": doc.id_b3, "status": "ERRO", "erro": str(erro)})
                continue
            doc.resumo_ia = _mesclar_resumo_ia(
                doc.resumo_ia,
                {"extracao_gerencial_dados": {
                    "documento_id_b3": resultado.get("documento_id_b3"),
                    "status": resultado.get("status"),
                    "extracao": resultado.get("extracao"),
                    "divergencias": resultado.get("divergencias") or [],
                    "problemas": resultado.get("problemas") or [],
                }},
            )
            session.commit()
            resumo["processados"] += 1
            if resultado.get("status") == STATUS_CONCORDANTE:
                resumo["gravados"] += 1
            elif resultado.get("status") == STATUS_FUNDO_PAPEL:
                # Fundo de papel não é "ignorado": os campos que não se
                # aplicam são pulados e a alavancagem é extraída.
                resumo["papel_parcial"] += 1
                if (resultado.get("extracao") or {}).get("alavancagem_pct") is not None:
                    resumo["papel_alavancagem_extraida"] += 1
                if (resultado.get("planilha") or {}).get("gravados"):
                    resumo["gravados"] += 1
            elif resultado.get("status") == "DIVERGENTE":
                resumo["divergentes"] += 1
            resumo["itens"].append({
                "ticker": ticker_doc,
                "documento_id_b3": doc.id_b3,
                "status": resultado.get("status"),
                "planilha": bool((resultado.get("planilha") or {}).get("gravados")),
                "neon": bool((resultado.get("neon") or {}).get("atualizado")),
                # As divergências vão para o resumo impresso da run, para
                # serem visíveis sem acesso ao Neon.
                "divergencias": resultado.get("divergencias") or [],
            })
    finally:
        session.close()
    return resumo


def _fabrica_nula():
    """Fábrica que falha ao abrir sessão: desliga a escrita no Neon."""

    def _abrir():
        raise RuntimeError("escrita no Neon desativada (--sem-neon)")

    return _abrir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticker", default="", help="Processar só este FII")
    parser.add_argument("--documento-id", type=int, default=None, help="ID interno do documento")
    parser.add_argument("--pendentes", action="store_true", help="Processar gerenciais pendentes de extração")
    parser.add_argument("--limite", type=int, default=20)
    parser.add_argument("--sem-planilha", action="store_true", help="Não gravar na planilha (só resumo_ia)")
    parser.add_argument("--sem-neon", action="store_true", help="Não gravar no Neon (só resumo_ia/planilha)")
    args = parser.parse_args()
    if not args.pendentes and not args.ticker and args.documento_id is None:
        parser.error("informe --ticker, --documento-id ou --pendentes")
    resumo = executar(
        ticker=args.ticker or None,
        documento_id=args.documento_id,
        limite=args.limite,
        com_planilha=not args.sem_planilha,
        com_neon=not args.sem_neon,
    )
    print(json.dumps(resumo, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

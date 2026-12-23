"""Aviso privado antes do OCR. Apenas protocolos novos desta descoberta."""
import os
import re
from datetime import timedelta
from services.datas_documentais import hoje, data_fonte
from services.rad_cvm import chave_ipe, DOWNLOAD

IMPORTANTES = {"fato relevante", "aviso aos acionistas", "aviso aos cotistas",
               "rendimentos", "nova emissao de cotas", "relatorio gerencial",
               "comunicado ao mercado", "apresentação de resultados",
               "demonstrações financeiras", "demonstracoes financeiras"}


def avisos(documentos, dia):
    linhas = []
    vistos = set()
    for item in documentos:
        tipo = str(item.get("tipo") or "")
        ticker = str(item.get("ticker") or "")
        entrega = data_fonte(item.get("entrega"))[0]
        if not entrega or not dia - timedelta(days=1) <= entrega <= dia:
            continue
        if tipo.lower() not in IMPORTANTES or not re.fullmatch("[A-Z0-9]{4,12}", ticker):
            continue
        codigo = str(item.get("id_origem") or "")
        if re.fullmatch("[0-9]{1,15}", codigo):
            fonte = "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=" + codigo
        else:
            chave = chave_ipe(item.get("origem") or "")
            if not chave:
                continue
            protocolo, seq, versao = chave
            fonte = (f"{DOWNLOAD}?Tela=ext&descTipo=IPE&CodigoInstituicao=1"
                     f"&numProtocolo={protocolo}&numSequencia={seq}&numVersao={versao}")
        if fonte not in vistos:
            vistos.add(fonte)
            linhas.append((tipo.lower() != "fato relevante",
                           f"{ticker} · {tipo} · {entrega:%d/%m}\n{fonte}"))
    return [linha for _, linha in sorted(linhas)]


def avisar(resultado):
    destino = os.getenv("TELEGRAM_ADMIN_ID", "")
    if not destino.isdigit() or os.getenv("AVISO_DOCUMENTAL") != "1":
        return
    itens = [d for bloco in resultado.por_ativo.values() for d in bloco["documentos"]]
    linhas = avisos(itens, hoje())
    if not linhas:
        return
    from atualizador_documentos import _enviar_mensagem_telegram
    for i in range(0, len(linhas), 10):
        texto = "Novos protocolos · aguardando processamento\n\n" + "\n\n".join(linhas[i:i+10])
        if not _enviar_mensagem_telegram(destino, texto):
            print("::warning::Aviso de protocolo não confirmado. Consulte a fila.")
            break

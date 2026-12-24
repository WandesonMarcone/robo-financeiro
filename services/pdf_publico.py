"""Leitura limitada de PDFs nas fontes oficiais."""
from urllib.parse import urlsplit

LIMITE = 32 * 1024 * 1024


class ErroFormatoPDFPublico(ValueError):
    """Resposta incompatível, com mensagem própria para a auditoria."""


def origem_permitida(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and not p.fragment and
                (p.netloc.lower(), p.path.lower()) in {
                    ("www.rad.cvm.gov.br", "/enet/frmdownloaddocumento.aspx"),
                    ("fnet.bmfbovespa.com.br", "/fnet/publico/downloaddocumento"),
                })
    except (ValueError, TypeError, AttributeError):
        return False


def ler_limitado(resposta):
    tamanho = resposta.headers.get("Content-Length")
    if tamanho and str(tamanho).isdigit() and int(tamanho) > LIMITE:
        raise ErroFormatoPDFPublico("PDF acima de 32 MiB")
    dados = bytearray()
    for bloco in resposta.iter_content(chunk_size=65536):
        if len(dados) + len(bloco) > LIMITE:
            raise ErroFormatoPDFPublico("PDF acima de 32 MiB")
        dados.extend(bloco)
    if not dados[:1024].lstrip().startswith(b"%PDF-"):
        raise ErroFormatoPDFPublico("Resposta sem assinatura PDF")
    return bytes(dados)

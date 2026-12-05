import base64
import binascii
import logging
import re

import requests
import time


logger = logging.getLogger(__name__)


def _eh_pdf(conteudo):
    return bool(conteudo) and conteudo.lstrip().startswith(b"%PDF")


def _normalizar_documento(conteudo):
    """Aceita PDF bruto ou o PDF em base64 devolvido pela FNET."""
    bruto = bytes(conteudo or b"").strip()
    if _eh_pdf(bruto):
        return bruto
    if not bruto or not re.fullmatch(rb"[A-Za-z0-9+/=\r\n\t ]+", bruto):
        return None
    try:
        decodificado = base64.b64decode(bruto, validate=False)
    except (binascii.Error, ValueError):
        return None
    return decodificado if _eh_pdf(decodificado) else None


class FnetDownloader:
    def __init__(self):
        self.session = requests.Session()
        self.ultimo_erro = None
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        }
        self.url_download = "https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento"

    def iniciar_sessao(self):
        try:
            url_inicial = "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
            self.session.get(url_inicial, headers=self.headers, timeout=10)
        except Exception:
            pass

    def _requisitar_documento(self, id_documento, *, stream=False):
        params = {"id": id_documento}
        try:
            return self.session.get(
                self.url_download, params=params, headers=self.headers,
                timeout=(10, 45), stream=stream,
            )
        except requests.TooManyRedirects:
            # Cookies antigos da FNET podem criar um ciclo entre páginas públicas.
            # O download em uma sessão limpa é público e não precisa de login.
            self.session.cookies.clear()
            headers = dict(self.headers)
            headers["Accept"] = "application/pdf,application/octet-stream,*/*;q=0.8"
            return requests.get(
                self.url_download, params=params, headers=headers,
                timeout=(10, 45), stream=stream,
            )

    def baixar_pdf(self, id_documento, max_bytes=None):
        self.ultimo_erro = None
        try:
            res = self._requisitar_documento(
                id_documento, stream=bool(max_bytes)
            )
            res.raise_for_status()
            tipo = (res.headers.get("Content-Type") or "").lower()
            if "html" in tipo or "json" in tipo:
                self.ultimo_erro = "RESPOSTA_INVALIDA"
                logger.warning(
                    "FNET documento %s: resposta HTML/JSON em vez de PDF",
                    id_documento,
                )
                res.close()
                return None
            if max_bytes:
                limite = int(max_bytes)
                tamanho = res.headers.get("Content-Length")
                # Base64 pode ser cerca de 4/3 maior que o PDF decodificado.
                if tamanho and str(tamanho).isdigit() and int(tamanho) > limite * 2:
                    self.ultimo_erro = "LIMITE_TAMANHO"
                    res.close()
                    return None
                partes = []
                total = 0
                for pedaco in res.iter_content(chunk_size=8192):
                    if not pedaco:
                        continue
                    total += len(pedaco)
                    if total > limite * 2:
                        self.ultimo_erro = "LIMITE_TAMANHO"
                        res.close()
                        return None
                    partes.append(pedaco)
                conteudo = b"".join(partes)
                res.close()
            else:
                conteudo = res.content
            documento = _normalizar_documento(conteudo)
            if not documento:
                self.ultimo_erro = "FORMATO_NAO_PDF"
                logger.warning(
                    "FNET documento %s: conteúdo não é PDF bruto nem base64",
                    id_documento,
                )
                return None
            if max_bytes and len(documento) > int(max_bytes):
                self.ultimo_erro = "LIMITE_TAMANHO"
                return None
            return documento
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            self.ultimo_erro = f"HTTP_{status or 'DESCONHECIDO'}"
            logger.warning("FNET documento %s: HTTP %s", id_documento, status)
            return None
        except requests.RequestException as exc:
            self.ultimo_erro = type(exc).__name__
            logger.warning("FNET documento %s: %s", id_documento, type(exc).__name__)
            return None

    def capturar_tudo(self, data_inicio):
        if not self.session.cookies:
            self.iniciar_sessao()

        url_pesquisa = "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
        documentos_gerais = []

        # Limite reduzido para 2000 por categoria. Seguro e não dá ban na B3.
        for start in range(0, 5000, 50):
            params = {
                'd': '1', 's': str(start), 'l': '50', 
                'tipoFundo': '1', 
                'dataInicial': data_inicio,
            }

            try:
                res = self.session.get(url_pesquisa, params=params, headers=self.headers, timeout=15)
                data = res.json().get('data', [])

                if not data:
                    break 

                for item in data:
                    descricao_fundo = item.get('descricaoFundo', '').upper()
                    id_doc = item.get('id')
                    data_ref = item.get('dataReferencia', '').replace('/', '-')
                    data_entrega = item.get('dataEntrega', '')

                    # A ETIQUETA PERFEITA CONTINUA AQUI
                    tipo_doc = item.get('tipoDocumento', 'Documento Sem Tipo').strip().title()

                    if id_doc:
                        documentos_gerais.append({
                            'id': str(id_doc),
                            'data_ref': data_ref,
                            'data_referencia': data_ref,
                            'data_entrega': data_entrega,
                            'nome_fundo': descricao_fundo,
                            'tipo_doc': tipo_doc
                        })

                time.sleep(1.5) # Pausa maior (1.5s) para o Firewall da B3 não nos pegar
            except Exception as e:
                break

        return documentos_gerais

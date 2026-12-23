import logging

import requests
import time


logger = logging.getLogger(__name__)


def _eh_pdf(conteudo):
    return bool(conteudo) and conteudo.lstrip().startswith(b"%PDF")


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

    def baixar_pdf(self, id_documento, max_bytes=None):
        self.ultimo_erro = None
        if not self.session.cookies:
            self.iniciar_sessao()
        params = {'id': id_documento}
        try:
            res = self.session.get(
                self.url_download,
                params=params,
                headers=self.headers,
                timeout=15,
                stream=bool(max_bytes),
            )
            res.raise_for_status()
            tipo = (res.headers.get("Content-Type") or "").lower()
            if "html" in tipo or "json" in tipo:
                self.ultimo_erro = "RESPOSTA_INVALIDA"
                logger.warning("FNET documento %s: resposta HTML/JSON em vez de PDF", id_documento)
                res.close()
                return None
            if max_bytes:
                limite = int(max_bytes)
                tamanho = res.headers.get("Content-Length")
                if tamanho and str(tamanho).isdigit() and int(tamanho) > limite:
                    self.ultimo_erro = "LIMITE_TAMANHO"
                    res.close()
                    return None
                partes = []
                total = 0
                for pedaco in res.iter_content(chunk_size=8192):
                    if not pedaco:
                        continue
                    total += len(pedaco)
                    if total > limite:
                        self.ultimo_erro = "LIMITE_TAMANHO"
                        res.close()
                        return None
                    partes.append(pedaco)
                conteudo = b"".join(partes)
                res.close()
                if _eh_pdf(conteudo):
                    return conteudo
                self.ultimo_erro = "FORMATO_NAO_PDF"
                return None
            conteudo = res.content
            if not _eh_pdf(conteudo):
                self.ultimo_erro = "FORMATO_NAO_PDF"
                logger.warning("FNET documento %s: conteúdo sem assinatura PDF", id_documento)
                return None
            return conteudo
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

        # Nunca relatar um prefixo truncado como busca completa.
        for start in range(0, 5000, 50):
            params = {
                'd': '1', 's': str(start), 'l': '50', 
                'tipoFundo': '1', 
                'dataInicial': data_inicio,
            }

            for tentativa in range(3):
                try:
                    res = self.session.get(url_pesquisa, params=params, headers=self.headers, timeout=15)
                    res.raise_for_status()
                    resposta = res.json()
                    if not isinstance(resposta, dict) or not isinstance(resposta.get("data"), list):
                        raise ValueError("FNET sem lista de documentos")
                    data = resposta["data"]
                    total = resposta.get("recordsFiltered")
                    if not data and total is not None and start < int(total):
                        raise ValueError("FNET página vazia antes do fim")
                    break
                except (requests.RequestException, ValueError, TimeoutError) as exc:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if tentativa == 2 or (status and 400 <= status < 500 and status != 429):
                        raise RuntimeError(f"FNET incompleto, página {start // 50 + 1}: {type(exc).__name__}") from exc
                    time.sleep(2 ** tentativa)

            if not data:
                break
            for item in data:
                descricao_fundo = (item.get('descricaoFundo') or '').upper()
                id_doc = item.get('id')
                data_ref = (item.get('dataReferencia') or '').replace('/', '-')
                data_entrega = item.get('dataEntrega', '')
                categoria = (item.get('categoriaDocumento') or '').strip()
                tipo_doc = (item.get('tipoDocumento') or '').strip()
                if categoria.casefold() == 'fato relevante' or not tipo_doc:
                    tipo_doc = categoria or 'Documento Sem Tipo'
                elif tipo_doc.casefold().startswith('outros comunicados') and categoria.casefold() == 'comunicado ao mercado':
                    tipo_doc = categoria
                tipo_doc = tipo_doc.title()
                if id_doc:
                    documentos_gerais.append({
                        'id': str(id_doc),
                        'data_ref': data_ref,
                        'data_referencia': data_ref,
                        'data_entrega': data_entrega,
                        'nome_fundo': descricao_fundo,
                        'cnpj_fundo': item.get('cnpjFundo'),
                        'tipo_doc': tipo_doc
                    })
            time.sleep(1.5) # Pausa maior (1.5s) para o Firewall da B3 não nos pegar
            if total is not None and start + len(data) >= int(total):
                break
            if len(data) != 50 and total is not None:
                raise RuntimeError(f"FNET página curta a partir de {start}")
        else:
            raise RuntimeError("FNET excedeu 5000 resultados, reduza a janela")
        return documentos_gerais

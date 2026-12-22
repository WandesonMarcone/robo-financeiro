import os
import io
import hashlib
import logging
import re
from datetime import datetime
from io import BytesIO
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload

logger = logging.getLogger("robo.drive")

_MIME_PASTA = "application/vnd.google-apps.folder"
_MIME_ATALHO = "application/vnd.google-apps.shortcut"
_PASTA_LOGOS_ACOES = "Ações"
_PASTA_LOGOS_FIIS = "FIIs"
_ALIAS_PASTA_FIIS = (
    "FIIs",
    "FII",
    "Fundos Imobiliários",
    "Fundos Imobiliarios",
)
_ALIAS_PASTA_ACOES = (
    "Ações",
    "Acoes",
)
_PASTA_LOGOS_ETFS = "ETFs"
_PASTA_LOGOS_BDRS = "BDRs"
_ALIAS_PASTA_ETFS = (
    "ETFs",
    "ETF",
)
_ALIAS_PASTA_BDRS = (
    "BDRs",
    "BDR",
)
_EXTENSOES_LOGO = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_CAMPOS_ARQUIVO_LOGO = "nextPageToken,files(id,name,mimeType,shortcutDetails)"
_LOGOS_FOLDER_PADRAO = "1CwnYl7lq5U49vVr-BZBNC737tfvyyhuW"


def _erro_arquivo_ausente(erro):
    """404/410 (ou notFound) do Drive: o arquivo ja nao existe."""
    status = getattr(erro, "status_code", None) or getattr(erro, "resp", None)
    if hasattr(status, "status"):
        status = status.status
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = None
    if status in (404, 410):
        return True
    texto = str(erro or "").lower()
    return (
        "file not found" in texto
        or "notfound" in texto
        or "httperror 404" in texto
        or "httperror 410" in texto
    )


class GoogleDriveManager:
    def __init__(self):
        client_id = os.environ.get('CLIENT_ID')
        client_secret = os.environ.get('CLIENT_SECRET')
        refresh_token = os.environ.get('REFRESH_TOKEN')
        self.root_folder_id = os.environ.get('DRIVE_ROOT_FOLDER_ID')

        if not all([client_id, client_secret, refresh_token]):
            print("⚠️ Faltam credenciais do Google Drive nas variáveis de ambiente!")

        self.creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            client_id=client_id,
            client_secret=client_secret,
            token_uri='https://oauth2.googleapis.com/token'
        )

        self.service = build('drive', 'v3', credentials=self.creds)

    def medir_armazenamento_robo(self, tempo_maximo_segundos=90, estado=None):
        """Conta a árvore em lotes; a próxima chamada retoma a última página.

        A cota da conta é independente da soma de arquivos do robô. O estado
        fica apenas na memória do servidor e é reiniciado se a raiz mudar.
        """
        import time

        sobre = self.service.about().get(
            fields="storageQuota(limit,usage,usageInDrive,usageInDriveTrash)"
        ).execute().get("storageQuota", {})
        estado = estado if estado is not None else {}
        if estado.get("raiz") != self.root_folder_id:
            estado.clear()
            estado.update({
                "raiz": self.root_folder_id,
                "pendentes": [(self.root_folder_id, None)] if self.root_folder_id else [],
                "robo_bytes": 0, "arquivos": 0, "pdfs": 0, "pastas": 0,
            })
        resultado = {
            "conta_usada_bytes": int(sobre.get("usage") or 0),
            "conta_limite_bytes": int(sobre.get("limit") or 0),
            "conta_lixeira_bytes": int(sobre.get("usageInDriveTrash") or 0),
            "raiz_configurada": bool(self.root_folder_id),
        }
        if not self.root_folder_id:
            resultado.update({"robo_bytes": 0, "arquivos": 0, "pdfs": 0,
                              "pastas": 0, "medicao_concluida": True})
            return resultado

        inicio = time.monotonic()
        pendentes = estado["pendentes"]
        while pendentes:
            if time.monotonic() - inicio >= max(5, int(tempo_maximo_segundos)):
                resultado.update({campo: estado[campo] for campo in
                                  ("robo_bytes", "arquivos", "pdfs", "pastas")})
                resultado.update({"medicao_concluida": False,
                                  "pastas_pendentes": len(pendentes)})
                return resultado
            pasta_id, pagina = pendentes[-1]
            resposta = self.service.files().list(
                q=f"'{pasta_id}' in parents and trashed = false",
                fields="nextPageToken,files(id,mimeType,size)",
                pageToken=pagina, pageSize=1000,
                supportsAllDrives=True, includeItemsFromAllDrives=True,
                corpora="allDrives",
            ).execute()
            proxima = resposta.get("nextPageToken")
            if proxima:
                pendentes[-1] = (pasta_id, proxima)
            else:
                pendentes.pop()
            for arquivo in resposta.get("files", []):
                if arquivo.get("mimeType") == _MIME_PASTA:
                    estado["pastas"] += 1
                    pendentes.append((arquivo["id"], None))
                else:
                    estado["arquivos"] += 1
                    estado["robo_bytes"] += int(arquivo.get("size") or 0)
                    if arquivo.get("mimeType") == "application/pdf":
                        estado["pdfs"] += 1
        resultado.update({campo: estado[campo] for campo in
                          ("robo_bytes", "arquivos", "pdfs", "pastas")})
        resultado["medicao_concluida"] = True
        return resultado

    def _obter_ou_criar_pasta(self, nome_pasta, parent_id=None):
        """Busca uma pasta por nome. Se não existir, cria automaticamente."""
        parent_id = parent_id or self.root_folder_id

        query = (
            f"name = '{nome_pasta}' and mimeType = 'application/vnd.google-apps.folder' "
            f"and '{parent_id}' in parents and trashed = false"
        )
        results = (
            self.service.files()
            .list(
                q=query,
                fields="files(id)",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
                corpora="allDrives",
            )
            .execute()
        )
        arquivos = results.get('files', [])

        if arquivos:
            return arquivos[0]['id']

        metadata = {
            'name': nome_pasta,
            'mimeType': 'application/vnd.google-apps.folder',
            'parents': [parent_id] if parent_id else []
        }
        pasta = (
            self.service.files()
            .create(body=metadata, fields='id', supportsAllDrives=True)
            .execute()
        )
        return pasta.get('id')

    def _limpar_e_extrair_ano_mes(self, mes_ref):
        """🛡️ Trava de segurança contra o erro da hora e tradutor de meses"""

        mapa_meses = {
            "01": "Janeiro", "1": "Janeiro",
            "02": "Fevereiro", "2": "Fevereiro",
            "03": "Março", "3": "Março",
            "04": "Abril", "4": "Abril",
            "05": "Maio", "5": "Maio",
            "06": "Junho", "6": "Junho",
            "07": "Julho", "7": "Julho",
            "08": "Agosto", "8": "Agosto",
            "09": "Setembro", "9": "Setembro",
            "10": "Outubro",
            "11": "Novembro",
            "12": "Dezembro"
        }

        try:
            mes_ref_limpo = str(mes_ref).strip().split(' ')[0] 

            if '-' in mes_ref_limpo:
                partes = mes_ref_limpo.split('-')
                ano = partes[0] if len(partes[0]) == 4 else partes[1]
                mes_num = partes[1] if len(partes[0]) == 4 else partes[0]
                mes_nome = mapa_meses.get(mes_num, mes_num)
                return ano, mes_nome

            ano_atual = datetime.now().strftime("%Y")
            mes_atual_num = datetime.now().strftime("%m")
            return ano_atual, mapa_meses.get(mes_atual_num, mes_atual_num)
        except:
            ano_atual = datetime.now().strftime("%Y")
            mes_atual_num = datetime.now().strftime("%m")
            return ano_atual, mapa_meses.get(mes_atual_num, mes_atual_num)

    # ==========================================
    # PERTENCIMENTO À PASTA DO ROBÔ (auditoria 15/12/2026, item a)
    # ==========================================
    # Os file_ids usados por análise/revisão vêm de ``url_pdf`` gravada no
    # banco. Sem conferir o ancestral, um ID trocado/adulterado no banco
    # faria o robô ler, mover ou apagar um arquivo pessoal qualquer da
    # mesma conta do Drive. Toda operação por ID sobre documento do robô
    # valida antes que a cadeia de pais chega à pasta raiz configurada
    # (``DRIVE_ROOT_FOLDER_ID``, a pasta DadosFinanceiros) e falha fechado:
    # fora da pasta, raiz não configurada ou consulta inconclusiva não
    # executam a operação.
    _PROFUNDIDADE_MAX_ANCESTRAL = 12

    @staticmethod
    def _id_mascarado(file_id):
        valor = str(file_id or "")
        return f"***{valor[-4:]}" if len(valor) > 4 else "***"

    def _pertencimento_raiz(self, file_id):
        """Classifica o arquivo em relação à pasta raiz do robô.

        Retorna ``(estado, meta)`` com estado em ``"dentro"``, ``"fora"``,
        ``"ausente"`` (404/410: já não existe) ou ``"inconclusivo"``
        (raiz não configurada, erro de consulta ou cadeia longa demais).
        ``meta`` é o metadado do próprio arquivo quando obtido.
        A própria pasta raiz não conta como "dentro": ela nunca deve ser
        lida/movida/apagada como se fosse um documento.
        """
        raiz = str(getattr(self, "root_folder_id", "") or "").strip()
        alvo = str(file_id or "").strip()
        if not raiz or not alvo:
            return "inconclusivo", None
        if alvo == raiz:
            return "fora", None
        try:
            meta = (
                self.service.files()
                .get(
                    fileId=alvo,
                    fields="id,parents,trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as erro:
            if _erro_arquivo_ausente(erro):
                return "ausente", None
            logger.warning(
                "Drive: pertencimento inconclusivo para arquivo %s",
                self._id_mascarado(alvo),
                exc_info=True,
            )
            return "inconclusivo", None
        # Sobe a cadeia de pais (um arquivo pode ter mais de um pai).
        fronteira = list(meta.get("parents") or [])
        visitados = {alvo}
        for _nivel in range(self._PROFUNDIDADE_MAX_ANCESTRAL):
            if raiz in fronteira:
                return "dentro", meta
            proximos = []
            for pai in fronteira:
                if not pai or pai in visitados:
                    continue
                visitados.add(pai)
                try:
                    meta_pai = (
                        self.service.files()
                        .get(
                            fileId=pai,
                            fields="id,parents",
                            supportsAllDrives=True,
                        )
                        .execute()
                    )
                except Exception as erro:
                    if _erro_arquivo_ausente(erro):
                        continue
                    logger.warning(
                        "Drive: ancestral inconclusivo para arquivo %s",
                        self._id_mascarado(alvo),
                        exc_info=True,
                    )
                    return "inconclusivo", meta
                proximos.extend(meta_pai.get("parents") or [])
            if not proximos:
                return "fora", meta
            fronteira = proximos
        logger.warning(
            "Drive: cadeia de pastas longa demais para arquivo %s; recusando",
            self._id_mascarado(alvo),
        )
        return "inconclusivo", meta

    def _exigir_dentro_da_raiz(self, file_id, operacao):
        """True só se o arquivo está comprovadamente na pasta do robô."""
        estado, _meta = self._pertencimento_raiz(file_id)
        if estado == "dentro":
            return True
        logger.warning(
            "Drive: %s recusada para arquivo %s (pertencimento=%s)",
            operacao,
            self._id_mascarado(file_id),
            estado,
        )
        return False

    # ==========================================
    # UPLOADS OFICIAIS COM HIERARQUIA PROFUNDA
    # ==========================================
    def _enviar_pdf(self, caminho, nome, pasta, chave=None):
        """Reaproveita apenas conteúdo verificado dentro da pasta de destino."""
        self.ultimo_pdf = None
        with open(caminho, "rb") as arquivo:
            resumo = hashlib.file_digest(arquivo, "sha256").hexdigest()
        seguro = nome.replace(chr(92), chr(92)*2).replace("'", chr(92)+"'")
        filtro = f"name = '{seguro}'"
        props = {"sha256": resumo}
        if chave:
            props["documento"] = str(int(chave))
            filtro = (f"({filtro} or appProperties has {{ key='documento' "
                      f"and value='{props['documento']}' }})")
        campos = "id,webViewLink,createdTime,sha256Checksum,appProperties"
        arquivos = self.service.files()
        token = None
        while True:
            pagina = arquivos.list(
                q=f"'{pasta}' in parents and trashed = false and {filtro}",
                fields=f"nextPageToken,incompleteSearch,files({campos})",
                pageSize=100, pageToken=token, supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            if pagina.get("incompleteSearch"):
                raise RuntimeError("Consulta incompleta no Drive")
            for item in pagina.get("files", []):
                anterior = (item.get("appProperties") or {}).get("documento")
                if anterior and anterior != props.get("documento"):
                    continue
                if item.get("sha256Checksum") == resumo and item.get("webViewLink"):
                    self.ultimo_pdf = item
                    return item
            token = pagina.get("nextPageToken")
            if not token:
                break
        item = arquivos.create(
            body={"name": nome, "parents": [pasta], "appProperties": props},
            media_body=MediaFileUpload(caminho, mimetype="application/pdf", resumable=True),
            fields=campos, supportsAllDrives=True,
        ).execute()
        if not item.get("webViewLink") or item.get("sha256Checksum") != resumo:
            raise RuntimeError("Upload sem confirmação de integridade")
        self.ultimo_pdf = item
        return item

    def upload_pdf_organizado(self, caminho_arquivo, nome_arquivo, ticker, mes_ref, tipo_ativo="FII", documento_id=None):
        try:
            ano, mes = self._limpar_e_extrair_ano_mes(mes_ref)

            doc_raiz_id = self._obter_ou_criar_pasta("Documentos", self.root_folder_id)
            pasta_tipo = "Ações" if str(tipo_ativo).upper() == "ACAO" else "Fundos Imobiliários"
            tipo_id = self._obter_ou_criar_pasta(pasta_tipo, parent_id=doc_raiz_id)
            ticker_id = self._obter_ou_criar_pasta(ticker, parent_id=tipo_id)
            ano_id = self._obter_ou_criar_pasta(ano, parent_id=ticker_id)
            mes_id = self._obter_ou_criar_pasta(mes, parent_id=ano_id)

            print(f"☁️ Estruturando Drive: Documentos -> {pasta_tipo} -> {ticker} -> {ano} -> {mes}")

            return self._enviar_pdf(caminho_arquivo, nome_arquivo, mes_id, documento_id)["webViewLink"]
        except Exception as e:
            print(f"❌ Erro ao organizar pastas no Google Drive: {e}")
            return None

    # ==========================================
    # MOTOR "HUMAN-IN-THE-LOOP" (REVISÃO MANUAL)
    # ==========================================
    def upload_pdf_revisao(self, caminho_arquivo, nome_arquivo, documento_id=None):
        """Salva o PDF temporariamente na pasta '⚠️ REVISÃO' (dentro da raiz 'Documentos')"""
        try:
            print(f"🚧 Enviando {nome_arquivo} para a pasta de REVISÃO...")
            
            # 1. Garante a existência da pasta raiz "Documentos"
            doc_raiz_id = self._obter_ou_criar_pasta("Documentos", self.root_folder_id)
            
            # 2. Cria ou localiza a pasta de REVISÃO dentro de "Documentos"
            revisao_id = self._obter_ou_criar_pasta("⚠️ REVISÃO", parent_id=doc_raiz_id)

            item = self._enviar_pdf(caminho_arquivo, nome_arquivo, revisao_id, documento_id)
            return item["id"], item["webViewLink"]
        except Exception as e:
            print(f"❌ Erro ao enviar para REVISÃO: {e}")
            return None, None

    def mover_arquivo(self, file_id, ticker, mes_ref, tipo_ativo="FII"):
        """Arrasta um arquivo do Limbo para a pasta oficial (Blindado com nova hierarquia)"""
        if not self._exigir_dentro_da_raiz(file_id, "movimentação"):
            return None
        try:
            ano, mes = self._limpar_e_extrair_ano_mes(mes_ref)
            
            doc_raiz_id = self._obter_ou_criar_pasta("Documentos", self.root_folder_id)
            pasta_tipo = "Ações" if str(tipo_ativo).upper() == "ACAO" else "Fundos Imobiliários"
            tipo_id = self._obter_ou_criar_pasta(pasta_tipo, parent_id=doc_raiz_id)
            ticker_id = self._obter_ou_criar_pasta(ticker, parent_id=tipo_id)
            ano_id = self._obter_ou_criar_pasta(ano, parent_id=ticker_id)
            mes_id = self._obter_ou_criar_pasta(mes, parent_id=ano_id)

            print(f"📦 Movendo arquivo {self._id_mascarado(file_id)} para Documentos/{pasta_tipo}/{ticker}/{ano}/{mes}...")

            file = self.service.files().get(
                fileId=file_id, fields='parents', supportsAllDrives=True
            ).execute()
            previous_parents = ",".join(file.get('parents', []))

            file_movido = self.service.files().update(
                fileId=file_id,
                addParents=mes_id,
                removeParents=previous_parents,
                fields='id, webViewLink',
                supportsAllDrives=True,
            ).execute()

            print("✅ Movimentação concluída com sucesso!")
            return file_movido.get('webViewLink')
        except Exception as e:
            print(f"❌ Erro ao mover arquivo no Drive: {e}")
            return None

    def mover_arquivo_da_revisao_por_id(self, file_id, ticker, mes_ref, novo_nome, tipo_ativo="FII"):
        if not self._exigir_dentro_da_raiz(file_id, "movimentação da revisão"):
            return None
        try:
            ano, mes = self._limpar_e_extrair_ano_mes(mes_ref)

            doc_raiz_id = self._obter_ou_criar_pasta("Documentos", self.root_folder_id)
            pasta_tipo = "Ações" if str(tipo_ativo).upper() == "ACAO" else "Fundos Imobiliários"
            tipo_id = self._obter_ou_criar_pasta(pasta_tipo, parent_id=doc_raiz_id)
            pasta_ticker_id = self._obter_ou_criar_pasta(ticker, parent_id=tipo_id)
            pasta_ano_id = self._obter_ou_criar_pasta(ano, parent_id=pasta_ticker_id)
            pasta_mes_id = self._obter_ou_criar_pasta(mes, parent_id=pasta_ano_id)

            arquivo_atual = self.service.files().get(
                fileId=file_id, fields='parents', supportsAllDrives=True
            ).execute()
            pastas_antigas = ",".join(arquivo_atual.get('parents', []))

            self.service.files().update(
                fileId=file_id,
                addParents=pasta_mes_id,
                removeParents=pastas_antigas,
                fields='id, parents',
                supportsAllDrives=True,
            ).execute()

            arquivo_renomeado = self.service.files().update(
                fileId=file_id,
                body={'name': novo_nome},
                fields='webViewLink',
                supportsAllDrives=True,
            ).execute()

            print(f"✅ Arquivo {novo_nome} aprovado e movido com sucesso para a nova estrutura!")
            return arquivo_renomeado.get('webViewLink')

        except Exception as e:
            print(f"❌ Erro ao aprovar, mover e renomear no Drive: {e}")
            return None

    def arquivo_existe(self, file_id):
        """True/False para existência conhecida; ``None`` se o Drive falhar.

        Um erro transitório não pode ser interpretado como arquivo inexistente,
        pois a auditoria poderia remover do Neon um documento ainda válido.
        """
        if not file_id:
            return False
        estado, meta = self._pertencimento_raiz(file_id)
        if estado == "ausente":
            return False
        if estado != "dentro":
            # Existe (ou não deu para confirmar), mas não é comprovadamente
            # um documento da pasta do robô: inconclusivo de propósito, para
            # a auditoria não apagar o registro no banco com base num
            # arquivo que não pertence ao robô.
            logger.warning(
                "Drive: existência inconclusiva para arquivo %s "
                "(pertencimento=%s)",
                self._id_mascarado(file_id),
                estado,
            )
            return None
        return bool((meta or {}).get("id")) and not (meta or {}).get("trashed")

    def deletar_arquivo(self, file_id):
        """Apaga o arquivo do Google Drive. 404/410 conta como ja apagado.

        Só apaga arquivo comprovadamente dentro da pasta do robô; fora
        dela (ou sem confirmação) retorna ``False`` sem tocar no arquivo,
        para o chamador manter o registro e tratar como falha.
        """
        if not file_id:
            return True
        estado, _meta = self._pertencimento_raiz(file_id)
        if estado == "ausente":
            print(f"🗑️ Arquivo {self._id_mascarado(file_id)} ja nao existia no Drive.")
            return True
        if estado != "dentro":
            logger.warning(
                "Drive: exclusão recusada para arquivo %s (pertencimento=%s)",
                self._id_mascarado(file_id),
                estado,
            )
            return False
        try:
            self.service.files().delete(
                fileId=file_id, supportsAllDrives=True
            ).execute()
            print(f"🗑️ Arquivo {self._id_mascarado(file_id)} apagado do Drive.")
            return True
        except Exception as e:
            if _erro_arquivo_ausente(e):
                print(f"🗑️ Arquivo {self._id_mascarado(file_id)} ja nao existia no Drive.")
                return True
            print(f"❌ Erro ao deletar arquivo: {type(e).__name__}")
            return False

    def _id_pasta_logos(self):
        try:
            import config
            configurado = getattr(config, "DRIVE_LOGOS_FOLDER_ID", "") or ""
        except Exception:
            configurado = ""
        return (
            os.environ.get("DRIVE_LOGOS_FOLDER_ID") or configurado or _LOGOS_FOLDER_PADRAO
        ).strip()

    def _escapar_query(self, valor):
        return str(valor).replace("\\", "\\\\").replace("'", "\\'")

    def _listar_drive(self, query, fields=_CAMPOS_ARQUIVO_LOGO, page_size=10):
        """Lista TODOS os arquivos da consulta, seguindo ``nextPageToken``.

        A API do Drive devolve no máximo ``page_size`` arquivos por
        resposta; sem paginar, pastas com mais arquivos que isso perdiam
        silenciosamente o restante (caso real, item 77: a pasta Ações
        tem 107 arquivos e só os 100 primeiros voltavam, e o sync
        apagava os 7 mais antigos do catálogo). O ``fields`` sempre
        inclui ``nextPageToken``, senão a API não o devolve.
        """
        campos = fields or _CAMPOS_ARQUIVO_LOGO
        if "nextPageToken" not in campos:
            campos = "nextPageToken," + campos
        params = {
            "q": query,
            "fields": campos,
            "pageSize": page_size,
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
        }
        arquivos = []
        pagina = None
        while True:
            try:
                resposta = (
                    self.service.files()
                    .list(corpora="allDrives", pageToken=pagina, **params)
                    .execute()
                )
            except Exception:
                logger.debug("Listagem allDrives falhou; tentando Drive pessoal", exc_info=True)
                resposta = (
                    self.service.files()
                    .list(pageToken=pagina, **params)
                    .execute()
                )
            arquivos.extend(resposta.get("files", []))
            pagina = resposta.get("nextPageToken")
            if not pagina:
                break
        return arquivos

    def _resolver_item_logo(self, item, esperar_pasta=False):
        """Segue atalho ate a pasta ou arquivo real da logo."""
        atual = item or {}
        visitados = set()
        while atual.get("mimeType") == _MIME_ATALHO:
            destino = (atual.get("shortcutDetails") or {}).get("targetId")
            if not destino or destino in visitados:
                return None
            visitados.add(destino)
            atual = (
                self.service.files()
                .get(
                    fileId=destino,
                    fields="id,name,mimeType,shortcutDetails",
                    supportsAllDrives=True,
                )
                .execute()
            )
        if esperar_pasta:
            mime = atual.get("mimeType")
            if mime and mime != _MIME_PASTA:
                return None
            return atual.get("id")
        if not atual.get("id"):
            return None
        return atual

    def resolver_pasta_logos(self, folder_id=None):
        """Resolve atalho para a pasta real de Ícones B3, sem confundir com Dados Financeiros."""
        alvo = (folder_id or self._id_pasta_logos()).strip()
        if not alvo:
            return None
        meta = (
            self.service.files()
            .get(
                fileId=alvo,
                fields="id,name,mimeType,shortcutDetails",
                supportsAllDrives=True,
            )
            .execute()
        )
        if meta.get("mimeType") == _MIME_ATALHO:
            destino = (meta.get("shortcutDetails") or {}).get("targetId")
            if not destino:
                logger.warning("Atalho de logos sem destino")
                return None
            return self.resolver_pasta_logos(destino)
        if meta.get("mimeType") != _MIME_PASTA:
            logger.warning("Destino de logos nao e pasta")
            return None
        return {"id": meta.get("id"), "name": meta.get("name")}

    def _nome_subpasta_logo(self, tipo):
        texto = str(tipo or "").lower()
        if texto.startswith("fii"):
            return _PASTA_LOGOS_FIIS
        if texto.startswith("etf"):
            return _PASTA_LOGOS_ETFS
        if texto.startswith("bdr"):
            return _PASTA_LOGOS_BDRS
        return _PASTA_LOGOS_ACOES

    def _aliases_subpasta_logo(self, tipo):
        texto = str(tipo or "").lower()
        if texto.startswith("fii"):
            return _ALIAS_PASTA_FIIS
        if texto.startswith("etf"):
            return _ALIAS_PASTA_ETFS
        if texto.startswith("bdr"):
            return _ALIAS_PASTA_BDRS
        return _ALIAS_PASTA_ACOES

    def _subpasta_logos(self, tipo, criar=False):
        raiz = self.resolver_pasta_logos()
        if not raiz:
            return None
        if raiz.get("id") and self.root_folder_id and raiz["id"] == self.root_folder_id:
            logger.warning("Pasta de logos coincide com DRIVE_ROOT_FOLDER_ID; recusando mistura")
            return None
        for nome in self._aliases_subpasta_logo(tipo):
            query = (
                f"name = '{self._escapar_query(nome)}' "
                f"and '{raiz['id']}' in parents and trashed = false"
            )
            for item in self._listar_drive(query):
                pasta_id = self._resolver_item_logo(item, esperar_pasta=True)
                if pasta_id:
                    return pasta_id
        if not criar:
            return None
        nome = self._nome_subpasta_logo(tipo)
        pasta = (
            self.service.files()
            .create(
                body={
                    "name": nome,
                    "mimeType": _MIME_PASTA,
                    "parents": [raiz["id"]],
                },
                fields="id",
                supportsAllDrives=True,
            )
            .execute()
        )
        return pasta.get("id")

    def _arquivo_logo_bate(self, nome, chave):
        texto = str(nome or "").strip()
        if not texto:
            return False
        base, ext = os.path.splitext(texto)
        raiz = re.sub(r"[^A-Z0-9]", "", base.upper())
        if chave not in raiz:
            return False
        if ext and ext.lower() not in _EXTENSOES_LOGO:
            return False
        return True

    def _buscar_logo_na_pasta(self, pasta, chave):
        nomes = []
        for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ""):
            nomes.append(f"{chave}{ext}")
            minusculo = f"{chave.lower()}{ext}"
            if minusculo not in nomes:
                nomes.append(minusculo)
        for nome in nomes:
            query = (
                f"'{pasta}' in parents and name = '{self._escapar_query(nome)}' "
                f"and trashed = false"
            )
            for item in self._listar_drive(query):
                arquivo = self._resolver_item_logo(item)
                if arquivo:
                    return arquivo
        vistos = set()
        for trecho in (chave, chave.lower()):
            if trecho in vistos:
                continue
            vistos.add(trecho)
            query = (
                f"'{pasta}' in parents and name contains '{self._escapar_query(trecho)}' "
                f"and trashed = false"
            )
            for item in self._listar_drive(query, page_size=50):
                if not self._arquivo_logo_bate(item.get("name"), chave):
                    continue
                arquivo = self._resolver_item_logo(item)
                if arquivo:
                    return arquivo
        return None

    def buscar_logo_catalogo(self, ticker: str, tipo: str = ""):
        """Localiza a logo no catálogo Ícones B3/Ações|FIIs|ETFs|BDRs. Não cria pastas."""
        chave = str(ticker or "").strip().upper()
        if not chave:
            return None
        pasta = self._subpasta_logos(tipo, criar=False)
        if pasta:
            achado = self._buscar_logo_na_pasta(pasta, chave)
            if achado:
                return achado
        raiz = self.resolver_pasta_logos()
        if not raiz or not raiz.get("id"):
            return None
        if raiz.get("id") and self.root_folder_id and raiz["id"] == self.root_folder_id:
            return None
        return self._buscar_logo_na_pasta(raiz["id"], chave)

    def listar_logos_pasta(self, tipo):
        """Lista os arquivos da subpasta de logos (Ações, FIIs, ETFs ou BDRs).

        Devolve dicts ``{id, name, mimeType}`` com atalhos já resolvidos
        para o arquivo real. Levanta ``ValueError`` quando a subpasta não é
        encontrada, para o chamador nunca confundir "pasta sumiu" com
        "pasta vazia" — a sincronização aborta nesse caso em vez de apagar
        o catálogo.
        """
        pasta = self._subpasta_logos(tipo, criar=False)
        if not pasta:
            raise ValueError(
                f"Subpasta de logos não encontrada (tipo={tipo!r})"
            )
        query = f"'{pasta}' in parents and trashed = false"
        arquivos = []
        for item in self._listar_drive(query, page_size=100):
            arquivo = self._resolver_item_logo(item)
            if arquivo and arquivo.get("id"):
                arquivos.append(arquivo)
        return arquivos

    def baixar_arquivo(self, file_id, max_bytes=None):
        """Baixa um documento do robô; ``None`` se fora da pasta do robô.

        A leitura por ID (análise/RAG/classificação) só acontece para
        arquivo comprovadamente dentro de ``DRIVE_ROOT_FOLDER_ID``.
        """
        if not self._exigir_dentro_da_raiz(file_id, "leitura"):
            return None
        from googleapiclient.http import MediaIoBaseDownload

        pedido = self.service.files().get_media(
            fileId=file_id, supportsAllDrives=True
        )
        buf = BytesIO()
        downloader = MediaIoBaseDownload(buf, pedido)
        concluido = False
        while not concluido:
            _, concluido = downloader.next_chunk()
            if max_bytes and buf.tell() > int(max_bytes):
                return None
        dados = buf.getvalue()
        if max_bytes and len(dados) > int(max_bytes):
            return None
        return dados

    def baixar_logo_catalogo(self, file_id: str):
        from googleapiclient.http import MediaIoBaseDownload

        pedido = self.service.files().get_media(
            fileId=file_id, supportsAllDrives=True
        )
        buf = BytesIO()
        downloader = MediaIoBaseDownload(buf, pedido)
        concluido = False
        while not concluido:
            _, concluido = downloader.next_chunk()
        return buf.getvalue()

    def salvar_logo_catalogo(self, ticker: str, conteudo_bytes: bytes, tipo: str = "", mime_type: str = "image/png"):
        """Grava logo nova em Ações/FIIs/ETFs/BDRs. Não sobrescreve e não torna pública."""
        chave = str(ticker or "").strip().upper()
        if not chave or not conteudo_bytes:
            return None
        existente = self.buscar_logo_catalogo(chave, tipo)
        if existente:
            return existente
        pasta = self._subpasta_logos(tipo, criar=True)
        if not pasta:
            return None
        extensao = ".png"
        mime = mime_type or "image/png"
        if mime == "image/jpeg":
            extensao = ".jpg"
        elif mime == "image/webp":
            extensao = ".webp"
        elif mime == "image/gif":
            extensao = ".gif"
        nome = f"{chave}{extensao}"
        media = MediaIoBaseUpload(BytesIO(conteudo_bytes), mimetype=mime, resumable=True)
        return (
            self.service.files()
            .create(
                body={"name": nome, "parents": [pasta]},
                media_body=media,
                fields="id,name,mimeType",
                supportsAllDrives=True,
            )
            .execute()
        )

    def tornar_logo_publica(self, file_id: str) -> bool:
        """Torna o arquivo visível para qualquer pessoa com o link (leitura).

        É o que permite à carteira exibir a miniatura do Drive no navegador.
        Mesmo padrão já usado para os PDFs do robô. Retorna True se a
        permissão foi criada; False se não foi possível (o arquivo continua
        restrito e a carteira usa o Logo.dev).
        """
        if not file_id:
            return False
        try:
            self.service.permissions().create(
                fileId=file_id,
                body={"type": "anyone", "role": "reader"},
                supportsAllDrives=True,
            ).execute()
            return True
        except Exception:
            logger.warning(
                "Não foi possível tornar pública a logo %s", file_id, exc_info=True
            )
            return False

    def salvar_logo_drive(self, ticker: str, conteudo_bytes: bytes, tipo: str = "") -> str:
        """Compatibilidade: grava no catálogo Ícones B3 sem ACL pública."""
        try:
            salvo = self.salvar_logo_catalogo(ticker, conteudo_bytes, tipo=tipo)
            return (salvo or {}).get("id")
        except Exception:
            logger.warning("Falha ao salvar logo de %s no Drive", ticker, exc_info=True)
            return None

    def upload_pdf(self, caminho_arquivo, nome_arquivo):
        print(f"☁️ Subindo {nome_arquivo} simples...")
        try:
            file_metadata = {
                'name': nome_arquivo,
                'parents': [self.root_folder_id] if self.root_folder_id else []
            }
            media = MediaFileUpload(caminho_arquivo, mimetype='application/pdf', resumable=True)
            arquivo = self.service.files().create(
                body=file_metadata,
                media_body=media,
                fields='id',
                supportsAllDrives=True,
            ).execute()
            file_id = arquivo.get('id')
            self.service.permissions().create(fileId=file_id, body={'type': 'anyone', 'role': 'reader'}).execute()
            link_final = self.service.files().get(
                fileId=file_id, fields='webViewLink', supportsAllDrives=True
            ).execute()
            return link_final.get('webViewLink')
        except Exception as e:
            return None

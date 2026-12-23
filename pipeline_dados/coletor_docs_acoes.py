"""Coleta de documentos IPE de acoes da CVM (CSV em ZIP).

Associa cada documento ao ``Ativo`` pelo CNPJ cadastrado (coluna
``ativos.cnpj``), nunca pelo ticker. A coleta é limitada à janela móvel dos
últimos 30 dias. Nao baixa o PDF nesta etapa: grava a URL.
"""

from services.datas_documentais import agora, coluna_data, data_fonte, hoje
import csv
import os
from services.rad_cvm import consultar, chave_ipe
import io
import zipfile
from datetime import date, datetime, timedelta

import requests

from sqlalchemy import or_

from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos, TipoAtivo
from pipeline_dados.coletor_fiis import ano_padrao_coleta, normalizar_cnpj

STATUS_ARQUIVO_INDISPONIVEL = "arquivo_indisponivel"
STATUS_ARQUIVO_INVALIDO = "arquivo_invalido"
STATUS_SEM_INFORMES = "sem_informes"
STATUS_SEM_ATIVOS = "sem_ativos"
STATUS_SEM_NOVOS = "sem_novos"
STATUS_GRAVADO = "gravado"
STATUS_ERRO = "erro"

URL_IPE = (
    "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/"
    "ipe_cia_aberta_{ano}.zip"
)

JANELA_DOCUMENTAL_DIAS = 30

TIPOS_DESEJADOS = frozenset(
    {
        "Fato Relevante",
        "Aviso aos Acionistas",
        "Comunicado ao Mercado",
        "Apresentação de Resultados",
        "Demonstrações Financeiras",
        "Relatório da Administração",
        "Assembleia",
        "Formulário de Referência",
        "Edital de Convocação",
        "Boletim de Voto a Distância",
    }
)


def janela_documental(referencia=None, dias=JANELA_DOCUMENTAL_DIAS):
    """Retorna a janela móvel permitida para documentos de ações."""
    referencia = referencia or hoje()
    if isinstance(referencia, datetime):
        referencia = referencia.date()
    from services.configuracoes_sistema import DATA_MINIMA_DOCUMENTAL
    return max(referencia - timedelta(days=max(1, int(dias))), DATA_MINIMA_DOCUMENTAL), referencia


def janela_documental_30_dias(referencia=None):
    """Compatibilidade para consumidores antigos e testes da janela padrão."""
    return janela_documental(referencia, JANELA_DOCUMENTAL_DIAS)


def janela_trimestral_documentos(referencia=None):
    """Compatibilidade: a coleta documental agora é limitada a 30 dias."""
    return janela_documental_30_dias(referencia)


class ResultadoColetaDocs:
    """Contagens da varredura IPE. Nao afirma sucesso se nada foi gravado."""

    def __init__(self, ano, data_inicio=None, data_fim=None):
        self.rad = "desativado"
        self.ultimo_ipe = None
        self.falha_ipe = None
        self.ano = ano
        self.data_inicio = data_inicio
        self.data_fim = data_fim
        self.status = STATUS_ERRO
        self.http_status = None
        self.informes_encontrados = 0
        self.gravados = 0
        self.ja_existentes = 0
        self.sem_ativo = 0
        self.ignorados_validacao = 0
        self.falhas_persistencia = 0
        self.erro = None
        self.documentos_novos = []
        self.por_ativo = {}

    def registrar_documento_novo(self, ticker, tipo, data, origem, entrega=None):
        bloco = self.por_ativo.setdefault(str(ticker), {"ticker": str(ticker), "novos": 0, "documentos": []})
        bloco["novos"] += 1
        item = {"entrega": entrega.isoformat() if entrega else None, "ticker": str(ticker), "tipo": str(tipo), "data": data.isoformat() if data else None, "origem": str(origem)}
        if len(bloco["documentos"]) < 30:
            bloco["documentos"].append(item)
        if len(self.documentos_novos) < 120:
            self.documentos_novos.append(item)

    def detalhes_painel(self):
        return {"falha_ipe": self.falha_ipe, "ultima_entrega_ipe": self.ultimo_ipe.isoformat() if self.ultimo_ipe else None,
                "dias_ipe": (self.data_fim - self.ultimo_ipe).days if self.ultimo_ipe and self.data_fim else None,
                "rad": self.rad, "ano": self.ano,
                "data_inicio": self.data_inicio.isoformat() if self.data_inicio else None,
                "data_fim": self.data_fim.isoformat() if self.data_fim else None,
                "status": self.status, "documentos_arquivo": self.informes_encontrados,
                "novos": self.gravados, "ja_existentes": self.ja_existentes, "sem_ativo": self.sem_ativo,
                "falhas_persistencia": self.falhas_persistencia, "ativos": list(self.por_ativo.values()),
                "documentos": self.documentos_novos}

    def mensagem_telegram(self):
        ano = (
            f"{self.data_inicio.strftime('%d/%m/%Y')} a {self.data_fim.strftime('%d/%m/%Y')}"
            if self.data_inicio and self.data_fim else str(self.ano)
        )
        if self.status == STATUS_ARQUIVO_INDISPONIVEL:
            codigo = self.http_status if self.http_status is not None else "—"
            return (
                f"Varredura de PDFs de acoes ({ano}): arquivo nao obtido na CVM "
                f"(HTTP {codigo}). Nenhum documento gravado."
            )
        if self.status == STATUS_ARQUIVO_INVALIDO:
            return (
                f"Varredura de PDFs de acoes ({ano}): arquivo obtido, mas invalido "
                "(ZIP/CSV ilegivel). Nenhum documento gravado."
            )
        if self.status == STATUS_SEM_INFORMES:
            return (
                f"Varredura de PDFs de acoes ({ano}): arquivo obtido, porem nenhum "
                "documento valido foi encontrado. Nenhum documento gravado."
            )
        if self.status == STATUS_SEM_ATIVOS:
            return (
                f"Varredura de PDFs de acoes ({ano}): {self.informes_encontrados} "
                "documento(s) no arquivo; nenhum CNPJ corresponde a uma acao "
                f"cadastrada. Sem ativo: {self.sem_ativo}. "
                f"Ignorados: {self.ignorados_validacao}. Nenhum documento gravado."
            )
        if self.status == STATUS_SEM_NOVOS:
            return (
                f"Varredura de PDFs de acoes ({ano}): {self.informes_encontrados} "
                "documento(s) no arquivo; nenhum documento novo. "
                f"Ja existentes: {self.ja_existentes}. Sem ativo: {self.sem_ativo}. "
                f"Ignorados: {self.ignorados_validacao}."
            )
        if self.status == STATUS_GRAVADO:
            return (
                f"Varredura de PDFs de acoes ({ano}) concluida.\n"
                f"Documentos novos gravados: {self.gravados}\n"
                f"Documentos no arquivo: {self.informes_encontrados}\n"
                f"Ja existentes: {self.ja_existentes}\n"
                f"Sem ativo correspondente: {self.sem_ativo}\n"
                f"Ignorados por validacao: {self.ignorados_validacao}\n"
                f"Falhas de persistencia: {self.falhas_persistencia}"
            )
        detalhe = self.erro or "falha de processamento"
        return (
            f"Varredura de PDFs de acoes ({ano}): falha de processamento ou "
            f"persistencia ({detalhe}). Gravados: {self.gravados}."
        )


def _coluna(nomes, trecho, padrao):
    for nome in nomes:
        if trecho in nome.upper():
            return nome
    return padrao


def _ler_zip_ipe(conteudo):
    with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
        nomes = [n for n in pacote.namelist() if n.lower().endswith(".csv")]
        if not nomes:
            return None
        if len(nomes) > 24 or sum(pacote.getinfo(n).file_size for n in nomes) > 128 * 1024 * 1024:
            raise ValueError("Volume IPE acima do limite")
        linhas = []
        for nome in nomes:
            with pacote.open(nome) as arquivo:
                leitor = csv.DictReader(
                    io.TextIOWrapper(arquivo, encoding="latin1"),
                    delimiter=";",
                )
                campos = leitor.fieldnames or []
                col_cnpj = _coluna(campos, "CNPJ", "CNPJ_Companhia")
                col_link = _coluna(campos, "LINK", "Link_Download")
                col_ref = coluna_data(campos, "Data_Referencia", "DT_REFER")
                col_entrega = coluna_data(campos, "Data_Entrega", "DataHoraEntrega", "DT_ENTREGA")
                col_pub = coluna_data(campos, "Data_Publicacao", "Data_Divulgacao", "Data")
                if not any((col_ref, col_entrega, col_pub)):
                    raise ValueError("IPE sem coluna de data conhecida")
                col_categoria = _coluna(campos, "CATEGORIA", "Categoria")
                col_assunto = _coluna(campos, "ASSUNTO", "Assunto")
                for linha in leitor:
                    linhas.append(
                        {
                            "cnpj": linha.get(col_cnpj),
                            "link": linha.get(col_link),
                            "data": linha.get(col_entrega) or linha.get(col_pub) or linha.get(col_ref),
                            "referencia": linha.get(col_ref),
                            "entrega": linha.get(col_entrega),
                            "publicacao": linha.get(col_pub),
                            "categoria": linha.get(col_categoria),
                            "assunto": linha.get(col_assunto),
                        }
                    )
        return linhas


def _mapa_acoes_por_cnpj(session):
    from services.cadastro_cnpj_oficial import ler_cadastro
    oficiais = ler_cadastro(session)
    mapa = {}
    consulta = session.query(Ativo).filter(Ativo.tipo == TipoAtivo.ACAO)
    for ativo in consulta:
        oficial = oficiais.get(str(ativo.ticker or "").upper())
        chave = oficial["cnpj"] if oficial else normalizar_cnpj(ativo.cnpj)
        if chave is None:
            continue
        if chave not in mapa:
            mapa[chave] = ativo
    return mapa


class RelatoriosAcoesCVM:
    """Varredura IPE. Nao acessa Google Sheets nem Telegram."""

    def __init__(self, session=None, http_get=None):
        self.session = session
        self.http_get = http_get

    def vasculhar_documentos(self, ano=None, ticker=None, data_inicio=None,
                             data_fim=None):
        session_propria = self.session is None
        session = self.session
        if session_propria:
            from atualizador_documentos import SessionDB

            session = SessionDB()

        from services.configuracoes_sistema import obter_janela_documentos_dias
        dias_configurados = obter_janela_documentos_dias(session, "ACAO")
        if data_fim is None:
            data_inicio, data_fim = janela_documental(dias=dias_configurados)
        else:
            limite_inicio, data_fim = janela_documental(data_fim, dias_configurados)
            data_inicio = max(data_inicio or limite_inicio, limite_inicio)
        from services.configuracoes_sistema import DATA_MINIMA_DOCUMENTAL
        if data_inicio:
            data_inicio = max(data_inicio, DATA_MINIMA_DOCUMENTAL)
        if data_inicio and data_fim and data_inicio > data_fim:
            raise ValueError("data_inicio deve ser anterior ou igual a data_fim")
        anos = (
            list(range(data_inicio.year, data_fim.year + 1))
            if data_inicio and data_fim else [ano or ano_padrao_coleta()]
        )
        ano_resultado = anos[0] if len(anos) == 1 else f"{anos[0]}-{anos[-1]}"
        resultado = ResultadoColetaDocs(ano_resultado, data_inicio, data_fim)
        ticker_filtro = str(ticker or "").strip().upper() or None
        obter = self.http_get if self.http_get is not None else requests.get

        try:
            linhas = []
            for ano_consulta in anos:
                try:
                    resposta = obter(URL_IPE.format(ano=ano_consulta), timeout=40)
                    resultado.http_status = getattr(resposta, "status_code", None)
                    if resultado.http_status != 200:
                        resultado.falha_ipe = STATUS_ARQUIVO_INDISPONIVEL
                        continue
                    linhas_ano = _ler_zip_ipe(resposta.content)
                    if linhas_ano is None:
                        resultado.falha_ipe = STATUS_ARQUIVO_INVALIDO
                        continue
                    linhas.extend(linhas_ano)
                except requests.RequestException:
                    resultado.falha_ipe = STATUS_ARQUIVO_INDISPONIVEL
                except (ValueError, zipfile.BadZipFile, csv.Error, OSError):
                    resultado.falha_ipe = STATUS_ARQUIVO_INVALIDO

            datas = (data_fonte(linha.get("entrega"))[0] for linha in linhas)
            resultado.ultimo_ipe = max((d for d in datas if d and d <= data_fim), default=None)
            mapa_cnpj = _mapa_acoes_por_cnpj(session)
            if os.getenv("CVM_RAD_ATIVO") == "1" and self.http_get is None:
                from services.cadastro_cnpj_oficial import ler_cadastro
                emissores = {}
                for item in ler_cadastro(session).values():
                    codigo = str(item.get("codigo_cvm") or "").strip().lstrip("0")
                    cnpj = normalizar_cnpj(item.get("cnpj"))
                    if codigo.isdigit() and cnpj in mapa_cnpj:
                        emissores.setdefault(codigo, set()).add(cnpj)
                unicos = {k: next(iter(v)) for k, v in emissores.items() if len(v) == 1}
                try:
                    with requests.Session() as http:
                        inicio_rad = max(data_inicio, data_fim - timedelta(days=1)) if os.getenv("JANELA_CURTA") == "true" else data_inicio
                        recentes = consultar(http, unicos, TIPOS_DESEJADOS, inicio_rad, data_fim)
                    linhas = recentes + linhas
                    resultado.rad = f"consultado:{len(recentes)}"
                except Exception as exc:
                    resultado.rad = "indisponivel:" + type(exc).__name__

            if resultado.falha_ipe and not linhas and not resultado.rad.startswith("consultado:"):
                resultado.status = resultado.falha_ipe
                return resultado

            # A URL do RAD e a do ZIP podem ordenar a query de formas diferentes.
            existentes = {}
            for (origem,) in session.query(DocumentosQualitativos.url_origem).filter(
                    DocumentosQualitativos.url_origem.isnot(None)).yield_per(1000):
                chave = chave_ipe(origem)
                if chave:
                    existentes[chave] = origem

            for linha in linhas:
                categoria = str(linha.get("categoria") or "").strip()
                if categoria not in TIPOS_DESEJADOS:
                    continue
                from services.configuracoes_sistema import tipo_documento_permitido
                if not tipo_documento_permitido(categoria, "ACAO", session):
                    resultado.ignorados_validacao += 1
                    continue

                cnpj_limpo = normalizar_cnpj(linha.get("cnpj"))
                link_pdf = str(linha.get("link") or "").strip()
                data_doc_str = str(linha.get("data") or "").strip()
                chave = chave_ipe(link_pdf)
                link_pdf = existentes.get(chave, link_pdf)
                assunto = str(linha.get("assunto") or "").strip() or None

                if cnpj_limpo is None or not link_pdf:
                    resultado.ignorados_validacao += 1
                    continue

                referencia, _ = data_fonte(linha.get("referencia"))
                entrega, instante = data_fonte(linha.get("entrega"))
                data_pub, _ = data_fonte(data_doc_str)
                if data_pub is None:
                    resultado.ignorados_validacao += 1
                    continue
                if data_inicio and data_pub < data_inicio:
                    continue
                if data_fim and data_pub > data_fim:
                    continue

                ativo = mapa_cnpj.get(cnpj_limpo)
                if ativo is None:
                    if ticker_filtro:
                        continue
                    resultado.informes_encontrados += 1
                    resultado.sem_ativo += 1
                    continue
                if ticker_filtro and str(ativo.ticker or "").upper() != ticker_filtro:
                    continue
                resultado.informes_encontrados += 1

                try:
                    if chave:
                        existentes[chave] = link_pdf
                    # Deduplica pelo link ORIGINAL da fonte. O `url_pdf` é
                    # sobrescrito com o link do Drive depois do upload
                    # (atualizador_documentos.py), então comparar só por
                    # ele deixava de reconhecer o documento e gravava
                    # duplicata. O `or_` com `url_pdf` cobre as linhas
                    # criadas antes da migration 0036 que ainda não foram
                    # processadas (o `url_pdf` delas ainda é o link
                    # original). O terceiro braço abaixo cobre as linhas
                    # legadas JÁ processadas antes da 0036: nelas o
                    # `url_pdf` já é o link do Drive e o `url_origem`
                    # é NULL — o link original se perdeu e nenhum dos
                    # dois braços acima as enxerga, então cada nova
                    # varredura da janela de 30 dias gravava duplicata
                    # (foi o que gerou os pares legado/novo de 01-04/12).
                    existe = (
                        session.query(DocumentosQualitativos)
                        .filter(
                            or_(
                                DocumentosQualitativos.url_origem == link_pdf,
                                DocumentosQualitativos.url_pdf == link_pdf,
                            )
                        )
                        .first()
                    )
                    if existe:
                        if entrega and (not existe.data_entrega or (instante and not existe.entregue_em)):
                            existe.data_entrega = entrega
                            existe.entregue_em = instante
                        if referencia and not existe.data_referencia:
                            existe.data_referencia = referencia
                        if session.is_modified(existe):
                            session.commit()
                        resultado.ja_existentes += 1
                        continue
                    # Linha legada sem link original: a identidade que
                    # resta é (ativo, data, tipo, assunto). O assunto
                    # discrimina comunicados distintos do mesmo dia e
                    # tipo (ex.: GGBR4 em 01/12 teve dois comunicados
                    # com assuntos diferentes — a tripla sozinha
                    # juntaria documentos distintos, por isso ela NÃO
                    # é usada como chave). Assunto vazio não discrimina
                    # e fica fora deste braço. Quando casa, a linha
                    # legada é REPARADA com o link original (o link
                    # volta a existir e as próximas varreduras a
                    # reconhecem pelo primeiro braço) em vez de gravar
                    # duplicata.
                    if assunto:
                        legado = (
                            session.query(DocumentosQualitativos)
                            .filter(
                                DocumentosQualitativos.ativo_id == ativo.id,
                                DocumentosQualitativos.data_publicacao == data_pub,
                                DocumentosQualitativos.tipo_documento == categoria,
                                DocumentosQualitativos.assunto == assunto,
                                DocumentosQualitativos.url_origem.is_(None),
                            )
                            .first()
                        )
                        if legado is not None:
                            legado.url_origem = link_pdf
                            legado.data_entrega = entrega
                            legado.entregue_em = instante
                            legado.data_referencia = referencia
                            session.commit()
                            resultado.ja_existentes += 1
                            continue
                    # Modelo por empresa (migração 0039): o documento
                    # pertence à EMPRESA (todos os tickers dela o veem),
                    # não só ao primeiro ticker com o CNPJ. O `ativo_id`
                    # continua sendo o ticker representante (primeiro com
                    # o CNPJ); o `empresa_id` é o que a exibição usa.
                    from services.empresas import empresa_id_do_ativo
                    session.add(
                        DocumentosQualitativos(
                            ativo_id=ativo.id,
                            empresa_id=empresa_id_do_ativo(session, ativo.id),
                            data_publicacao=data_pub,
                            data_referencia=referencia,
                            data_entrega=entrega,
                            entregue_em=instante,
                            descoberto_em=agora(),
                            tipo_documento=categoria,
                            url_pdf=link_pdf,
                            url_origem=link_pdf,
                            assunto=assunto,
                            status_processamento="PENDENTE_ACAO",
                        )
                    )
                    session.commit()
                    resultado.gravados += 1
                    resultado.registrar_documento_novo(ativo.ticker, categoria, data_pub, link_pdf, entrega)
                except Exception:
                    session.rollback()
                    resultado.falhas_persistencia += 1

            if resultado.gravados > 0:
                resultado.status = STATUS_GRAVADO
            elif resultado.ja_existentes > 0:
                resultado.status = STATUS_SEM_NOVOS
            elif resultado.informes_encontrados == 0:
                resultado.status = STATUS_SEM_INFORMES
            else:
                resultado.status = STATUS_SEM_ATIVOS
            return resultado
        except Exception as erro:
            resultado.status = STATUS_ERRO
            resultado.erro = type(erro).__name__
            return resultado
        finally:
            if session_propria and session is not None:
                session.close()


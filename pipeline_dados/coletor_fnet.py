"""Coleta de documentos de FIIs no FNET (B3).

Associa cada documento a um ``Ativo`` FII ja cadastrado (ticker e isca de
nome), nunca cria ``PENDENTE-*`` nem consulta Google Sheets. Prioriza o CNPJ do fundo quando informado pela FNET.
"""

from services.datas_documentais import agora, data_fonte, hoje as hoje_brasil
import unicodedata
import re
from datetime import datetime, timedelta

from config import MAPA_ISCAS_MASTER
from modules.identidade_fiis import ativo_fii_por_cnpj
from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos, TipoAtivo
from pipeline_dados.tipos_documento import normalizar_tipo_documento

STATUS_SEM_INFORMES = "sem_informes"
STATUS_SEM_ATIVOS = "sem_ativos"
STATUS_SEM_NOVOS = "sem_novos"
STATUS_PARCIAL = "parcial"
STATUS_GRAVADO = "gravado"
STATUS_ERRO = "erro"

DIAS_PADRAO = 30


def _data_na_janela(data_documento, dias=DIAS_PADRAO, hoje=None, data_minima=None):
    hoje = hoje or hoje_brasil()
    if data_minima is None:
        from services.configuracoes_sistema import DATA_MINIMA_DOCUMENTAL
        data_minima = DATA_MINIMA_DOCUMENTAL
    limite = hoje - timedelta(days=max(1, int(dias)))
    if data_minima is not False:
        limite = max(limite, data_minima)
    return limite <= data_documento <= hoje


def normalizar_texto(texto):
    if texto is None:
        return ""
    sem_acento = "".join(
        c
        for c in unicodedata.normalize("NFD", str(texto))
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sem_acento.upper().split())


class ResultadoVarreduraFnet:
    """Contagens da varredura FNET. Nao afirma sucesso se nada foi gravado."""

    def __init__(self, dias):
        self.dias = dias
        self.status = STATUS_ERRO
        self.informes_encontrados = 0
        self.gravados = 0
        self.ja_existentes = 0
        self.sem_ativo = 0
        self.ignorados_validacao = 0
        self.falhas_persistencia = 0
        self.erro = None
        # Auditoria curta para o painel. Só entram documentos novos e o limite
        # impede que uma busca ampla transforme o histórico num depósito de dados.
        self.documentos_novos = []
        self.por_ativo = {}
        # Nomes devolvidos pela FNET que não puderam ser relacionados a um
        # ticker. Mantemos uma amostra para corrigir aliases sem transformar
        # a notificação em uma lista interminável.
        self.nomes_sem_ativo = []

    def registrar_documento_novo(self, ticker, tipo, data, id_origem, entrega=None):
        resumo = self.por_ativo.setdefault(str(ticker), {"ticker": str(ticker), "novos": 0, "documentos": []})
        resumo["novos"] += 1
        item = {"entrega": entrega.isoformat() if entrega else None, "ticker": str(ticker), "tipo": str(tipo), "data": data.isoformat() if data else None, "id_origem": str(id_origem)}
        if len(resumo["documentos"]) < 30:
            resumo["documentos"].append(item)
        if len(self.documentos_novos) < 120:
            self.documentos_novos.append(item)

    def detalhes_painel(self):
        return {
            "dias": self.dias, "status": self.status,
            "informes_b3": self.informes_encontrados, "novos": self.gravados,
            "ja_existentes": self.ja_existentes, "sem_ativo": self.sem_ativo,
            "falhas_persistencia": self.falhas_persistencia,
            "ativos": list(self.por_ativo.values()), "documentos": self.documentos_novos,
            "nomes_sem_ativo": self.nomes_sem_ativo,
        }

    def mensagem_telegram(self):
        janela = f"ultimos {self.dias} dia(s)"
        if self.status == STATUS_SEM_INFORMES:
            return (
                f"Varredura FNET de FIIs ({janela}): nenhum documento retornado "
                "pela B3. Nenhum documento gravado."
            )
        if self.status == STATUS_SEM_ATIVOS:
            return (
                f"Varredura FNET de FIIs ({janela}): {self.informes_encontrados} "
                "documento(s) na B3; nenhum nome corresponde a um FII cadastrado. "
                f"Sem ativo: {self.sem_ativo}. Ignorados: {self.ignorados_validacao}. "
                "Nenhum documento gravado."
            )
        if self.status == STATUS_PARCIAL:
            return (
                f"Varredura FNET de FIIs ({janela}) parcial.\n"
                f"Documentos novos gravados: {self.gravados}\n"
                f"Documentos na B3: {self.informes_encontrados}\n"
                f"Ja existentes: {self.ja_existentes}\n"
                f"Sem ativo correspondente: {self.sem_ativo}\n"
                f"Ignorados pelo filtro/validacao: {self.ignorados_validacao}\n"
                f"Falhas de persistencia: {self.falhas_persistencia}"
            )
        if self.status == STATUS_SEM_NOVOS:
            return (
                f"Varredura FNET de FIIs ({janela}): {self.informes_encontrados} "
                "documento(s) na B3; nenhum documento novo. "
                f"Ja existentes: {self.ja_existentes}. Sem ativo: {self.sem_ativo}. "
                f"Ignorados: {self.ignorados_validacao}."
            )
        if self.status == STATUS_GRAVADO:
            return (
                f"Varredura FNET de FIIs ({janela}) concluida.\n"
                f"Documentos novos gravados: {self.gravados}\n"
                f"Documentos na B3: {self.informes_encontrados}\n"
                f"Ja existentes: {self.ja_existentes}\n"
                f"Sem ativo correspondente: {self.sem_ativo}\n"
                f"Ignorados por validacao: {self.ignorados_validacao}\n"
                f"Falhas de persistencia: {self.falhas_persistencia}"
            )
        detalhe = self.erro or "falha de processamento"
        return (
            f"Varredura FNET de FIIs ({janela}): falha de processamento ou "
            f"persistencia ({detalhe}). Gravados: {self.gravados}."
        )


def _iscas_do_ticker(ticker):
    iscas = [normalizar_texto(ticker)]
    extra = MAPA_ISCAS_MASTER.get(ticker)
    if extra:
        texto = normalizar_texto(extra)
        if texto and texto not in iscas:
            iscas.append(texto)
    return [i for i in iscas if i]


def _ticker_embutido(nome):
    """Extrai ticker quando a própria descrição FNET o informa."""
    texto = normalizar_texto(nome)
    encontrados = re.findall(r"(?<![A-Z0-9])[A-Z]{4,6}11(?![A-Z0-9])", texto)
    return encontrados[0] if len(set(encontrados)) == 1 else None


def _pares_fiis(session):
    pares = []
    consulta = session.query(Ativo).filter(Ativo.tipo == TipoAtivo.FII)
    por_id = {}
    for ativo in consulta:
        ticker = str(ativo.ticker or "").strip().upper()
        if not ticker:
            continue
        iscas = _iscas_do_ticker(ticker)
        pares.append((ativo, iscas))
        por_id[ativo.id] = iscas
    # O mapa manual cobre apenas parte dos FIIs. Quando o catálogo oficial já
    # relacionou o ativo a uma empresa, seus nomes também são chaves válidas
    # para a resposta da B3/FNET.
    try:
        from pipeline_dados.modelos_catalogo import Empresa, EmpresaAtivo
        linhas = (
            session.query(EmpresaAtivo.ativo_id, Empresa.nome, Empresa.nome_comercial, Empresa.razao_social)
            .join(Empresa, Empresa.id == EmpresaAtivo.empresa_id)
            .filter(EmpresaAtivo.ativo_id.in_(list(por_id)))
            .all()
        )
        for ativo_id, *nomes in linhas:
            iscas = por_id.get(ativo_id, [])
            for nome in nomes:
                chave = normalizar_texto(nome)
                if chave and chave not in iscas:
                    iscas.append(chave)
    except Exception:
        # O coletor continua funcional em bases antigas sem o catálogo novo.
        pass
    return pares


def _cnpj(valor):
    digitos = re.sub(r"[^0-9]", "", str(valor or ""))
    return digitos if len(digitos) == 14 and len(set(digitos)) > 1 else None


def _encontrar_ativo(nome_fundo, pares, cnpj_fundo=None, referencia=None):
    chave = _cnpj(cnpj_fundo)
    if chave:
        correspondentes = [a for a, _ in pares if _cnpj(a.cnpj) == chave]
        if correspondentes:
            return ativo_fii_por_cnpj(correspondentes, chave, referencia)
        # Nunca usar o nome para substituir um CNPJ divergente.
        pares = [(a, nomes) for a, nomes in pares if not _cnpj(a.cnpj)]

    nome = normalizar_texto(nome_fundo)
    if not nome:
        return None
    ticker = _ticker_embutido(nome)
    if ticker:
        for ativo, iscas in pares:
            if str(ativo.ticker or "").strip().upper() == ticker:
                return ativo
        return None
    opcoes = [a for a, nomes in pares if any(i and i in nome for i in nomes)]
    return opcoes[0] if len(opcoes) == 1 else None


def _parse_data_ref(valor):
    if valor is None:
        return None
    texto = str(valor).strip().replace("/", "-")
    if not texto:
        return None
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto[:10], fmt).date()
        except (TypeError, ValueError):
            continue
    return None


def _data_referencia_documento(doc):
    """Retorna a data de referência informada pela B3/FNET.

    ``dataEntrega`` é a data/hora de protocolo e não deve ser usada para
    definir o mês de competência. O campo legado ``data_ref`` permanece como
    fallback para manter compatibilidade com coletores antigos e fixtures.
    """
    return _parse_data_ref(
        doc.get("data_referencia") or doc.get("data_ref")
    )


class ColetorFnet:
    """Varredura FNET. Nao acessa Google Sheets nem Telegram."""

    def __init__(self, session=None, capturar_tudo=None):
        self.session = session
        self.capturar_tudo = capturar_tudo

    def coletar(self, dias=None, ticker=None, permitir_backfill=False):
        ticker_filtro = str(ticker or "").strip().upper() or None
        session_propria = self.session is None
        session = self.session
        if session_propria:
            from atualizador_documentos import SessionDB

            session = SessionDB()

        from services.configuracoes_sistema import obter_janela_documentos_dias
        janela_configurada = obter_janela_documentos_dias(session, "FII")
        limite_dias = 30 if permitir_backfill else janela_configurada
        dias = limite_dias if dias is None else min(max(1, int(dias)), limite_dias)
        resultado = ResultadoVarreduraFnet(dias)

        from services.configuracoes_sistema import DATA_MINIMA_DOCUMENTAL
        inicio_busca = hoje_brasil() - timedelta(days=dias)
        data_busca = (inicio_busca if permitir_backfill else max(inicio_busca, DATA_MINIMA_DOCUMENTAL)).strftime("%d/%m/%Y")
        try:
            if self.capturar_tudo is not None:
                documentos = self.capturar_tudo(data_busca)
            else:
                from fnet_scraper import FnetDownloader

                documentos = FnetDownloader().capturar_tudo(data_busca)

            if not documentos:
                resultado.status = STATUS_SEM_INFORMES
                return resultado

            pares = _pares_fiis(session)
            vistos = set()

            for doc in documentos:
                id_doc = str(doc.get("id") or "").strip()
                nome_fundo = doc.get("nome_fundo")
                tipo_bruto = str(doc.get("tipo_doc") or "").strip() or "Documento"
                tipo_doc = normalizar_tipo_documento(tipo_bruto, "FII") or tipo_bruto
                if permitir_backfill and tipo_doc != "Relatorio Gerencial":
                    resultado.ignorados_validacao += 1
                    continue
                from services.configuracoes_sistema import tipo_documento_permitido
                if not tipo_documento_permitido(tipo_doc, "FII", session):
                    resultado.ignorados_validacao += 1
                    continue
                data_referencia = _data_referencia_documento(doc)

                entrega, instante = data_fonte(doc.get("data_entrega"))
                if not id_doc or not (data_referencia or entrega):
                    resultado.ignorados_validacao += 1
                    continue
                # A entrega controla a janela. Para legado sem protocolo, usar
                # competência só para filtrar, sem inventar uma data de entrega.
                data_janela = entrega or data_referencia
                if not _data_na_janela(data_janela, dias, data_minima=False if permitir_backfill else None):
                    resultado.ignorados_validacao += 1
                    continue
                if id_doc in vistos:
                    continue
                vistos.add(id_doc)

                ativo = _encontrar_ativo(
                    nome_fundo, pares, doc.get("cnpj_fundo"), data_janela)
                if ativo is None:
                    if not ticker_filtro:
                        resultado.sem_ativo += 1
                        resultado.informes_encontrados += 1
                        nome_sem_ativo = normalizar_texto(nome_fundo)
                        if nome_sem_ativo and nome_sem_ativo not in resultado.nomes_sem_ativo and len(resultado.nomes_sem_ativo) < 50:
                            resultado.nomes_sem_ativo.append(nome_sem_ativo)
                    continue
                if ticker_filtro and str(ativo.ticker or "").upper() != ticker_filtro:
                    continue
                # Em busca isolada, os totais exibidos referem-se somente ao
                # ativo solicitado, não a toda a resposta da B3.
                resultado.informes_encontrados += 1

                try:
                    existe = (
                        session.query(DocumentosQualitativos)
                        .filter(DocumentosQualitativos.id_b3 == id_doc)
                        .first()
                    )
                    if existe:
                        if entrega and (not existe.data_entrega or (instante and not existe.entregue_em)):
                            existe.data_entrega = entrega
                            existe.entregue_em = instante
                            session.commit()
                        resultado.ja_existentes += 1
                        continue
                    session.add(
                        DocumentosQualitativos(
                            ativo_id=ativo.id,
                            id_b3=id_doc,
                            # Sem competência, usar a entrega só no campo
                            # obrigatório e como alternativa para a pasta.
                            data_publicacao=data_referencia or entrega,
                            data_referencia=data_referencia,
                            data_entrega=entrega,
                            entregue_em=instante,
                            descoberto_em=agora(),
                            tipo_documento=tipo_doc,
                            assunto=(
                                f"{data_referencia.isoformat() if data_referencia else 'SEM_REFERENCIA'} "
                                f"BACKFILL_GERENCIAL_ENTREGA:{data_janela.isoformat()}"
                                if permitir_backfill else str(
                                    doc.get("data_referencia")
                                    or doc.get("data_ref")
                                    or ""
                                )
                            ),
                            status_processamento="PENDENTE",
                        )
                    )
                    session.commit()
                    resultado.gravados += 1
                    resultado.registrar_documento_novo(ativo.ticker, tipo_doc, data_referencia, id_doc, entrega)
                except Exception:
                    session.rollback()
                    resultado.falhas_persistencia += 1

            if resultado.gravados > 0 and resultado.sem_ativo > 0:
                resultado.status = STATUS_PARCIAL
            elif resultado.ja_existentes > 0 and resultado.sem_ativo > 0:
                resultado.status = STATUS_PARCIAL
            elif resultado.gravados > 0:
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


from datetime import date, datetime
from typing import List, Optional
from sqlalchemy import Column, Integer, String, Float, Date, DateTime, ForeignKey, UniqueConstraint, Enum, Text
from sqlalchemy.orm import declarative_base, relationship, Mapped, mapped_column
import enum

Base = declarative_base()


class ConfiguracaoSistema(Base):
    """Configurações operacionais editáveis pela Central de Controle."""

    __tablename__ = "configuracoes_sistema"

    chave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[str] = mapped_column(Text, nullable=False)
    descricao: Mapped[Optional[str]] = mapped_column(Text)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.now
    )

class TipoAtivo(enum.Enum):
    ACAO = "ACAO"
    FII = "FII"

class Ativo(Base):
    __tablename__ = 'ativos'

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    # 0042. data_publicacao é o campo legado. Nunca inferir divulgação a partir dele.
    data_referencia: Mapped[Optional[date]] = mapped_column(Date)
    data_entrega: Mapped[Optional[date]] = mapped_column(Date)
    entregue_em: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    descoberto_em: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    drive_criado_em: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Modelo por empresa (migração 0039): o CNPJ é único por EMPRESA
    # (em `empresas.cnpj`), não por ticker — ON e PN da mesma emissora
    # guardam o MESMO CNPJ em `ativos`, e ele pode ser NULL até o sync
    # CVM resolver. A restrição UNIQUE do legado foi removida na 0039.
    cnpj: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    tipo: Mapped[TipoAtivo] = mapped_column(Enum(TipoAtivo), nullable=False)
    # Auditoria de entrada (migração 0039): quando o ativo entrou e por
    # qual caminho (RADAR_AUTO_ADD, SINCRONIZAR_UNIVERSO, ...). Linhas
    # antigas ficam NULL (sem dado inventado).
    criado_em: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    fonte: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    dados_acoes: Mapped[List["DadosFinanceirosAcoes"]] = relationship(back_populates="ativo", cascade="all, delete-orphan")
    dados_fiis: Mapped[List["DadosFinanceirosFiis"]] = relationship(back_populates="ativo", cascade="all, delete-orphan")
    documentos: Mapped[List["DocumentosQualitativos"]] = relationship(back_populates="ativo", cascade="all, delete-orphan")

class DadosFinanceirosAcoes(Base):
    __tablename__ = 'dados_financeiros_acoes'
    __table_args__ = (UniqueConstraint('ativo_id', 'data_referencia', 'tipo_doc', name='uix_dados_acoes'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ativo_id: Mapped[int] = mapped_column(ForeignKey('ativos.id'), nullable=False)
    data_referencia: Mapped[date] = mapped_column(Date, nullable=False)
    tipo_doc: Mapped[str] = mapped_column(String(10), nullable=False) # Ex: 'ITR', 'DFP'
    # Momento em que o dado foi efetivamente persistido pela coleta.
    # Permanece opcional para preservar os registros históricos existentes.
    data_coleta: Mapped[Optional[datetime]] = mapped_column(DateTime)

    # --- BALANÇO PATRIMONIAL ---
    ativo_total: Mapped[Optional[float]] = mapped_column(Float)
    patrimonio_liquido: Mapped[Optional[float]] = mapped_column(Float)
    caixa: Mapped[Optional[float]] = mapped_column(Float)
    passivo_total: Mapped[Optional[float]] = mapped_column(Float)
    divida_bruta: Mapped[Optional[float]] = mapped_column(Float) # Empréstimos/Debêntures
    divida_curto_prazo: Mapped[Optional[float]] = mapped_column(Float)  # 👈 ADICIONADO
    divida_longo_prazo: Mapped[Optional[float]] = mapped_column(Float)  # 👈 PADRONIZADO
    divida_liquida: Mapped[Optional[float]] = mapped_column(Float)      # 👈 ADICIONADO

    # --- D.R.E (RESULTADOS) ---
    receita: Mapped[Optional[float]] = mapped_column(Float)
    lucro_bruto: Mapped[Optional[float]] = mapped_column(Float)
    ebitda: Mapped[Optional[float]] = mapped_column(Float)
    resultado_financeiro: Mapped[Optional[float]] = mapped_column(Float)
    lucro_liquido: Mapped[Optional[float]] = mapped_column(Float)

    # --- FLUXO DE CAIXA ---
    fco: Mapped[Optional[float]] = mapped_column(Float) # Caixa Operacional

    ativo: Mapped["Ativo"] = relationship(back_populates="dados_acoes")

class DadosFinanceirosFiis(Base):
    __tablename__ = 'dados_financeiros_fiis'
    __table_args__ = (UniqueConstraint('ativo_id', 'data_referencia', name='uix_dados_fiis'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ativo_id: Mapped[int] = mapped_column(ForeignKey('ativos.id'), nullable=False)
    data_referencia: Mapped[date] = mapped_column(Date, nullable=False)

    # --- INDICADORES FINANCEIROS (XML Mensal/Trimestral) ---
    patrimonio_liquido: Mapped[Optional[float]] = mapped_column(Float)
    ativo_total: Mapped[Optional[float]] = mapped_column(Float)
    disponibilidades_caixa: Mapped[Optional[float]] = mapped_column(Float)
    rendimento_por_cota: Mapped[Optional[float]] = mapped_column(Float)

    # --- NOVOS INDICADORES DE MERCADO E OPERACIONAIS ---
    cotistas: Mapped[Optional[int]] = mapped_column(Integer)                # Quantidade total de cotistas
    cotas_emitidas: Mapped[Optional[float]] = mapped_column(Float)          # Total de cotas no mercado
    receita_imoveis: Mapped[Optional[float]] = mapped_column(Float)         # Receita bruta de locação/imóveis
    resultado_ligado_venda: Mapped[Optional[float]] = mapped_column(Float)  # Lucro na venda de ativos/imóveis

    # --- INDICADORES FÍSICOS E GERENCIAIS (XML / Informe) ---
    vacancia_fisica: Mapped[Optional[float]] = mapped_column(Float)       # Em Porcentagem (%)
    vacancia_financeira: Mapped[Optional[float]] = mapped_column(Float)   # Em Porcentagem (%)
    despesas_taxas: Mapped[Optional[float]] = mapped_column(Float)        # Taxas de adm/gestão no período

    # --- PROVENIÊNCIA E CAMPOS DO COMPLEMENTO (lote 12/12) ---
    # As colunas já existiam na tabela, mas o modelo não as mapeava e o
    # coletor nunca as preenchia: `data_coleta` era NULL nas 155 linhas
    # e `valor_patrimonial_cotas` / `percentual_dividend_yield_mes`
    # (que o complemento do informe mensal traz) nunca eram lidos.
    # Vacância NÃO vem do informe mensal (não existe nesse arquivo) e
    # continua sem fonte aqui — ela só existe nos relatórios gerenciais.
    data_coleta: Mapped[Optional[datetime]] = mapped_column(DateTime)
    fonte: Mapped[Optional[str]] = mapped_column(String(255))
    fonte_primaria: Mapped[Optional[str]] = mapped_column(String(255))
    url_origem: Mapped[Optional[str]] = mapped_column(String(500))
    valor_patrimonial_cotas: Mapped[Optional[float]] = mapped_column(Float)
    percentual_dividend_yield_mes: Mapped[Optional[float]] = mapped_column(Float)

    ativo: Mapped["Ativo"] = relationship(back_populates="dados_fiis")

class TarefaLonga(Base):
    """Estado persistente de comandos demorados do Telegram."""

    __tablename__ = 'tarefas_longas'

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(60), nullable=False)
    ano: Mapped[Optional[int]] = mapped_column(Integer)
    chat_id: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    iniciado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)
    concluido_em: Mapped[Optional[datetime]] = mapped_column(DateTime)
    resultado: Mapped[Optional[str]] = mapped_column(Text)
    erro: Mapped[Optional[str]] = mapped_column(Text)


class EventoOperacional(Base):
    """Auditoria persistente de varreduras, comandos e falhas operacionais."""

    __tablename__ = 'eventos_operacionais'

    id: Mapped[int] = mapped_column(primary_key=True)
    origem: Mapped[str] = mapped_column(String(30), nullable=False, default="SISTEMA", index=True)
    tipo: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    ticker: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="EM_ANDAMENTO", index=True)
    mensagem: Mapped[Optional[str]] = mapped_column(Text)
    erro: Mapped[Optional[str]] = mapped_column(Text)
    detalhes: Mapped[Optional[str]] = mapped_column(Text)
    iniciado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now, index=True)
    concluido_em: Mapped[Optional[datetime]] = mapped_column(DateTime)


class HistoricoNotificacao(Base):
    """Registro administrativo das notificações geradas pelo robô.

    O status representa o resultado do envio à API do Telegram; não afirma que
    o destinatário leu a mensagem.
    """

    __tablename__ = 'historico_notificacoes'

    id: Mapped[int] = mapped_column(primary_key=True)
    canal: Mapped[str] = mapped_column(String(30), nullable=False, default="TELEGRAM")
    tipo: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    ticker: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    destinatario: Mapped[Optional[str]] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="GERADA", index=True)
    resumo: Mapped[Optional[str]] = mapped_column(Text)
    erro: Mapped[Optional[str]] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now, index=True)
    enviado_em: Mapped[Optional[datetime]] = mapped_column(DateTime)
    audiencia: Mapped[str] = mapped_column(String(20), nullable=False, default="USUARIO")
    usuario_id: Mapped[Optional[int]] = mapped_column(Integer)


class DocumentosQualitativos(Base):
    __tablename__ = 'documentos_qualitativos'
    __table_args__ = (UniqueConstraint('ativo_id', 'url_pdf', name='uix_docs_url'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ativo_id: Mapped[int] = mapped_column(ForeignKey('ativos.id'), nullable=False, index=True) # 👈 Índice adicionado
    # Modelo por empresa (migração 0039): a empresa dona do documento.
    # Todos os tickers da empresa veem os documentos dela (a exibição
    # busca por `empresa_id` ou pelos tickers da empresa); o `ativo_id`
    # continua sendo o ticker representante. NULL em documentos antigos
    # até o backfill da 0039 (ou quando o ativo ainda não tem empresa).
    empresa_id: Mapped[Optional[int]] = mapped_column(ForeignKey('empresas.id'), nullable=True, index=True)
    data_publicacao: Mapped[date] = mapped_column(Date, nullable=False, index=True)          # 👈 Índice adicionado para ordenação rápida
    tipo_documento: Mapped[str] = mapped_column(String(255), nullable=False)

    url_pdf: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Link original da fonte (CVM). O `url_pdf` é sobrescrito com o link
    # do Drive depois do upload; sem esta coluna a deduplicação do
    # coletor de ações (por `url_pdf == link`) deixava de reconhecer o
    # documento e gravava duplicata. Preenchida na coleta; nunca
    # sobrescrita pelo atualizador.
    url_origem: Mapped[Optional[str]] = mapped_column(String(500), nullable=True, index=True)
    # Tentativas do job de retry (item 11 do espaço): quantas vezes o
    # documento em ERRO_DOWNLOAD/ERRO_DRIVE já voltou à fila. Ao atingir
    # o limite, o erro é persistente e não é mais tentado
    # automaticamente. `ultimo_retry_em` guarda a última tentativa
    # (horário de Brasília, naive) para o limite de 1 vez por dia.
    tentativas_retry: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ultimo_retry_em: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    texto_extraido: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    assunto = Column(Text, nullable=True)
    id_b3: Mapped[Optional[str]] = mapped_column(String(50), unique=True, nullable=True)
    
    # 🚀 ADICIONADO INDEX=TRUE PARA ACELERAR AS QUERIES DO RAIO-X E DA VARREDURA
    status_processamento: Mapped[str] = mapped_column(String(20), default="SALVO", nullable=False, index=True) 
    
    hash_sha256: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    resumo_ia: Mapped[Optional[str]] = mapped_column(Text, nullable=True) 
    log_erro: Mapped[Optional[str]] = mapped_column(Text, nullable=True) 
    data_atualizacao: Mapped[Optional[datetime]] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=True)

    ativo: Mapped["Ativo"] = relationship(back_populates="documentos")

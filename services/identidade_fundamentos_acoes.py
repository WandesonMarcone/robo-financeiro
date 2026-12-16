"""Resolve identidade oficial utilizando o mesmo parser do cadastro central."""
from datetime import date
from pipeline_dados.coletor_catalogo_cvm import ColetorCatalogoCVM
from services.cadastro_cnpj_oficial import extrair_cadastro

def mapa_fca(geral, valores):
    # Compatibilidade com fixtures antigas; o arquivo oficial tem ambas as colunas.
    geral = geral.copy()
    valores = valores.copy()
    if "Nome_Empresarial" not in geral:
        geral["Nome_Empresarial"] = geral["CNPJ_Companhia"]
    if "Data_Fim_Negociacao" not in valores:
        valores["Data_Fim_Negociacao"] = ""
    mapa, _ = extrair_cadastro(geral,valores)
    return {ticker: dict(item, classe="ACAO", fonte_cadastro="FCA_CVM") for ticker,item in mapa.items()}

def emissores_fca(geral):
    """CNPJ -> Nome_Empresarial do cadastro geral do FCA.

    Independe do filtro de tipo/mercado de ``extrair_cadastro``: é o
    que permite resolver o emissor de um ticker que o vínculo por
    ticker não alcançou (CSNA3/RAIZ55). CNPJ com nomes divergentes no
    arquivo fica fora (ambiguidade não se resolve chutando).
    """
    from pipeline_dados.coletor_catalogo_cvm import _texto
    from services.cadastro_cnpj_oficial import cnpj_valido
    if "CNPJ_Companhia" not in geral or "Nome_Empresarial" not in geral:
        return {}
    nomes_por_cnpj = {}
    for _, linha in geral.iterrows():
        cnpj = cnpj_valido(linha.get("CNPJ_Companhia"))
        nome = _texto(linha.get("Nome_Empresarial"))
        if cnpj and nome:
            nomes_por_cnpj.setdefault(cnpj, set()).add(nome)
    return {cnpj: next(iter(nomes))
            for cnpj, nomes in nomes_por_cnpj.items() if len(nomes) == 1}

class IdentidadeFCA:
    def __init__(self, http_get=None, ano=None):
        self.coletor = ColetorCatalogoCVM(http_get=http_get)
        self.ano = ano or date.today().year
        self.mapa = None
        self.emissores = {}
        self.falha = None

    def _garantir_mapa(self):
        if self.mapa is None:
            self.mapa = {}
            try:
                geral, valores, _ = self.coletor.baixar_dataframes(self.ano)
                self.mapa = mapa_fca(geral, valores)
                self.emissores = emissores_fca(geral)
                print(f"FCA {self.ano}: {len(self.mapa)} vínculos para coleta de fundamentos")
                if not self.mapa:
                    self.falha = "SEM_VINCULOS"
            except Exception as exc:
                self.falha = type(exc).__name__
                print(f"FCA {self.ano}: {self.falha}: {str(exc)[:200]}")
        return self.mapa

    def __call__(self, ticker):
        return self._garantir_mapa().get(ticker)

    def por_cnpj(self, ticker, cnpj):
        """Identidade oficial pelo CNPJ, quando o vínculo por ticker falha.

        Fallback da reconciliação (CSNA3/RAIZ55 em 16/12/2026): o FCA
        não vinculou o ticker (tipo/mercado fora do filtro de
        ``extrair_cadastro``), mas o CNPJ já gravado em ``ativos`` é
        válido e o emissor existe no arquivo oficial. O nome vem do
        próprio FCA (``Nome_Empresarial`` do emissor dono do CNPJ),
        nunca chutado. Sem CNPJ válido, sem emissor no FCA ou com
        nomes divergentes para o mesmo CNPJ, devolve ``None`` e a
        órfã segue ``sem_identidade``, como hoje.
        """
        from services.cadastro_cnpj_oficial import cnpj_valido
        cnpj = cnpj_valido(cnpj)
        if not cnpj:
            return None
        self._garantir_mapa()
        nome = self.emissores.get(cnpj)
        if not nome:
            # Emissor fora do cadastro geral: tenta os vínculos já
            # resolvidos (mesmo CNPJ, outra classe da mesma emissora).
            nomes = {
                item.get("nome_emissor")
                for item in self.mapa.values()
                if item.get("cnpj") == cnpj and item.get("nome_emissor")
            }
            if len(nomes) != 1:
                return None
            nome = nomes.pop()
        return {"ticker": ticker, "cnpj": cnpj,
                "nome_emissor": nome, "classe": "ACAO",
                "fonte_cadastro": "FCA_CVM_POR_CNPJ"}

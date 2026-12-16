# Reconciliação planilha × `ativos` — órfãos e backfill

## O problema

Caminhos de entrada (Radar, Oportunidades, catálogo CVM) gravam em
`ativos` (Neon), mas a linha na planilha (BD_Acoes/BD_FIIs) só era
criada pela descoberta do garimpo, que exige passar no filtro de valor
(`eh_oportunidade_acao`/`eh_oportunidade_fii`). Aprovado pelo Radar por
movimento e reprovado no filtro de fundamentos = órfão para sempre:
em 16/12/2026 eram 20 ações (ASAI3, AUAU3, AXIA3, AZUL3, AZZA3, BRKM5,
CMIG3, CPLE3, CSAN3, CSNA3, IGTI11, ISAE3, MGLU3, MOTV3, MRVE3, NATU3,
PCAR3, RAIZ55, SAPR4, YDUQ3) + o FII RZTR11 fora da planilha, mesmo com
snapshot EOD, fundamentos e proventos no Neon. BSLI3/BSLI4 também estão
fora, mas suspensos e sem cotação — ficam fora até voltarem a negociar
(sem decisão específica em contrário).

## Desenho (contínuo, nas rodadas normais)

`services/reconciliacao_planilha.py` (leitura pura) lista os órfãos da
classe ausentes da aba com fechamento > 0 em `mercado_cotacoes_eod` na
data de referência mais recente. Órfão sem cotação recente não entra e
aparece como `sem_cotacao` no log/resumo da rodada
(`reconciliacao_acoes=...` / `reconciliacao_fiis=...` e
`digest["reconciliacao"]`). Neon fora do ar → lista vazia, garimpo segue
como antes (nunca levanta exceção).

Os scrapers colocam as reconciliadas **primeiro** na fila de novatas,
dentro do teto existente (2 ações/rodada, 3 FIIs/rodada); a descoberta
preenche só as vagas restantes. Reconciliação roda **mesmo sem
Fundamentus** (preço via Yahoo, indicadores omitidos quando inválidos).
Ação órfã exige identidade FCA confirmada, como a descoberta (CNPJ em
AJ, nome do emissor em AH); sem identidade, não entra e fica logada em
`sem_identidade`. **Fallback por CNPJ** (CSNA3/RAIZ55, pendentes na
execução de 16/12/2026, que fechou 115/35): se o vínculo FCA por
ticker falhar, o garimpo usa o CNPJ já gravado em `ativos` — só com
dígitos verificadores válidos e nome do emissor confirmado no
cadastro geral do FCA pelo CNPJ (`IdentidadeFCA.por_cnpj`, fonte
`FCA_CVM_POR_CNPJ`). CNPJ ausente/inválido ou emissor fora do FCA
segue `sem_identidade`, nunca chute. FII órfão segue a precedência de classificação
existente (catálogo verificado > segmento da fonte; RZTR11 = Híbrido/
Misto) e, sem evidência, Tipo/Setor = N/D — classificação pendente é
estado honesto, nunca chute. Reconciliada **não** passa por
`_registrar_novatas_no_universo`/`_registrar_novatos_fiis_no_universo`:
já está em `ativos`, não conta no teto diário Radar+Oportunidades nem
redispara fundamentos/informes. Idempotente: criada a linha, o ticker
sai da fila sozinho; nenhuma linha existente é removida ou reordenada.

Ritmo contínuo: 20 ações a 2/rodada ≈ 10 rodadas de garimpo de ações;
RZTR11 entra na primeira rodada de FIIs.

## Backfill de uma vez (manual, decisão separada)

Para fechar a fila sem esperar as rodadas:
`scripts/reconciliar_planilha.py`, executado pelo workflow manual
**Reconciliar planilha (backfill manual de órfãos)**
(`.github/workflows/reconciliar-planilha.yml`, só `workflow_dispatch`).

1. **Dry-run primeiro** (padrão do workflow): imprime o plano
   (órfãos, `sem_cotacao`, contagens atuais), sem escrever nada.
2. **Executar** (input `executar` marcado): o primeiro passo é o
   **backup prévio** das abas BD_Acoes e BD_FIIs — export de valores
   **e** fórmulas (`valueRenderOption=FORMULA`) em JSON fora da
   planilha, subido como artifact `backup-reconciliacao-planilha`
   (retenção 30 dias). Se o backup falhar, nada é escrito.
3. A inclusão chama o próprio garimpo com `somente_reconciliacao=True`
   e teto elevado só nessa execução — mesmo caminho testado da rodada
   normal (identidade FCA, classificação, escrita célula a célula só
   com dado válido), sem Telegram e sem tocar linhas existentes.
4. **Validação** automática no resultado (gravado no arquivo de backup
   e impresso no log): contagens antes/depois, linhas criadas
   (ticker + linha — calculadas antes do `batch_update`, que reescreve
   os ranges com prefixo da aba; foi o defeito do `criadas: []` em
   16/12/2026), pendentes, `sem_cotacao`, `sem_identidade`, falhas. Esperado com a
   foto de 16/12/2026: BD_Acoes **117** (119 em `ativos` − BSLI3/BSLI4
   sem cotação), BD_FIIs **35**. Conferir nome/setor das 20, Tipo/Setor
   do RZTR11 (Híbrido/Misto) e carimbos; `universo_acoes_autorizadas`
   sincroniza para 117 no sync seguinte; snapshot EOD seguinte sem
   órfãos com cotação.
5. **Rollback**, se algo sair errado: baixar o artifact e rodar
   `python -m scripts.reconciliar_planilha --rollback <backup.json>
   --confirmar` num ambiente com as credenciais — limpa somente as
   linhas registradas como criadas, conferindo o ticker de cada linha
   antes (linha divergente não é tocada). Equivalente manual: apagar
   as linhas listadas no resultado (linhas novas no fim das abas) ou
   restaurar as abas do backup (valores+fórmulas). O Neon não é tocado
   em nenhum dos dois sentidos.

Rodar o backfill de novo é seguro: sem órfãos reconciliáveis, ele não
cria linha nenhuma (idempotência).

## Riscos conhecidos

- Alguma das 20 pode não resolver identidade FCA na execução: fica em
  `sem_identidade`/pendentes e entra numa rodada seguinte — não entra
  linha sem identidade.
- Fundamentus fora do ar na hora do backfill: as linhas entram com
  preço do Yahoo e sem os indicadores da fonte; a rodada seguinte
  completa. Se preferir linha completa de uma vez, executar com o
  Fundamentus respondendo (o dry-run não testa a fonte).
- A posição da linha nova pressupõe aba contígua sem linhas em branco
  no meio (comportamento atual dos scrapers); backup + validação de
  contagens são a rede de segurança.
- Enquanto houver fila de órfãos, a reconciliação priorizada pode
  adiar descoberta por oportunidade em algumas rodadas — temporário e
  declarado no log.

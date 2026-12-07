# Dossiê — 6 tombos com aluguéis simultâneos (validação de negócio)

Escopo: os 6 casos do veredito `C` em
`ajustes/status_pendencias_45_veredito_20261201.csv`. Todos são tombos
repetidos com **dois (ou três) aluguéis simultâneos em aberto** no legado, com
clientes diferentes, e status divergente entre `controle-interno` e
`prod_14_11`.

Arquivos de apoio:

- `ajustes/tombos_duplicados_6_de_para.csv` — **de/para por cópia** (nova).
- `ajustes/tombos_duplicados_6_copias.csv` — cada cópia nas 3 bases.
- `ajustes/tombos_duplicados_6_eventos.csv` — movimentos e manutenções por cópia.
- `/tmp/opencode/tombos6_decisoes.csv` — template de decisão (a preencher).
- `/tmp/opencode/corrigir_tombos6_dryrun.py` — validador/plano dry-run.

## Causa raiz (confirmada)

O módulo de ALUGUEL decide o que migrar **por tombo**, não por equipamento.
Em `movimentos/migracao_aluguel.py`:

1. `_ignorados_entrega_substituicao()` devolve o tombo inteiro quando o último
   movimento de **uma** das cópias é a entrega de uma substituição (`SA`).
2. `_buscar_ultimos_movimentos_aluguel()` monta `dict_ultimo_mov` com **uma**
   linha por tombo (`selecionar_equipamento_por_tombo`).
3. O laço pula o tombo inteiro; a SUBSTITUIÇÃO migra apenas a cópia da entrega.

Resultado: a outra cópia, que tinha **aluguel aberto no legado e cliente no
Parquet**, fica sem movimento e cai para DISPONÍVEL. Os 6 tombos estão todos em
`ajustes/aluguel_ignorados_substituicao.csv` — é a assinatura exata do problema.

```
3639  -> ignorado por SA 119385 (equip 43078)
6521  -> ignorado por SA 118479 (equip 41894)
46187 -> ignorado por SA 500530 (equip 43447)
48439 -> ignorado por SA 281747 (equip 79809)
50357 -> ignorado por SA 504645 (equip 58906)
54713 -> ignorado por SA 555662 (equip 123680)
```

Isso não é um problema só dos 6: qualquer tombo repetido em que uma cópia tem
SA de entrega e a outra tem aluguel aberto perde o segundo aluguel. Os 6 são os
casos em que o Parquet confirma **dois clientes distintos** para o mesmo tombo.

## Resumo por tombo

| tombo | cópia sem aluguel (local) | aluguel aberto no legado | cliente no Parquet | evidência de máquina distinta |
|---|---|---|---|---|
| 3639 | 3639 ESTABILIZADOR (org 1115) | 2006-03-09, cli 780 | 780 (setor **NAO LOCALIZADO**) | tipo ≠ do 43078 (MONITOR) |
| 6521 | 6521 PEDESTAL (org 1115) | 2017-06-08, cli 1661 | 1661 MOREIA EVENTOS | tipo ≠ do 41894 (MICRO) |
| 46187 | 80538 MICRO (org 1115) | 2022-12-13, cli 134 | 134 SINDIONIBUS | nome/org diferentes; sem serial |
| 48439 | 57133 MONITOR (org 1115) | 2022-10-21, cli 3163 | 3163 MOREIA MANUTENÇÃO | **serial idêntico** ao 79809 |
| 50357 | 80067 TRANSFORMADOR (org 1122) | 2022-11-16, cli 3847 | 3847 TÉCNICO ALUCOM | sem serial; duas orgs |
| 54713 | 123671 MULTIFUNCIONAL (org 1122) | 2023-10-09, cli 3605 | 3605 MOREIA LOCAÇÃO | **serial idêntico** aos outros dois |

Contratos do Parquet são **IDs novos** do refatorado (não `contracts.number`):
`371` = O Município de Barbalha, `281` = Secretaria Municipal de Saúde (Granja),
`13` = SEMIT, `64` = PM Tauá/SEDERHI.

## Caso a caso

### 3639 — provável máquina distinta, mas cliente inconsistente
- 3639 (org 1115): ESTABILIZADOR MAXTRON 300VA, serial 207001019. Aluguel de
  2006-03-09 para "P M DE CAUCAIA - PROCURADORIA – FÓRUM", sem devolução.
- 43078 (org 1122): MONITOR 19" GOLDENTEC, serial 39531N19121180. SA em
  2022-05-17 para Barbalha (contrato 371); local ALUGADO.
- O cliente 780 está no setor/departamento **NAO LOCALIZADO** no legado; o
  de/para leva para o customer 72 `NAO LOCALIZADO` (address 871).
- **Recomendação:** não recriar o aluguel agora. Aluguel de 20 anos sem
  devolução e cliente sem cadastro válido não sustentam um movimento novo.
  Validar se o estabilizador está mesmo em Caucaia; se estiver, corrigir o
  cadastro do cliente antes.

### 6521 — máquina distinta, aluguel recriável
- 6521 (org 1115): PEDESTAL MICROFONE. Aluguel de 2017-06-08 para MOREIA
  TECNOLOGIA - EVENTOS (cli 1661), sem devolução.
- 41894 (org 1122): MICRO I5. SA em 2022-02-04 para Granja (contrato 281);
  local ALUGADO.
- **Recomendação:** recriar aluguel **avulso** em 2017-06-08 para o customer
  1275 / address 4221, org 1115. Confirmar que o pedestal segue com a Moreia.

### 46187 — máquina distinta, aluguel recriável
- 80538 (org 1115): MICRO I5 ...GRAVADORA DVD. Aluguel de 2022-12-13 para
  SINDIONIBUS/ETUFOR (cli 134), sem devolução.
- 43447 (org 1122): MICRO I5 ...LEITOR CARTÃO. SA em 2023-01-03 para Irauçuba;
  local ALUGADO.
- **Recomendação:** recriar aluguel **avulso** em 2022-12-13 para o customer
  149 / address 2944, org 1115.

### 48439 — forte indício de cadastro duplicado
- 57133 e 79809 são MONITOR 19" GOLDENTEC com o **mesmo serial**
  `HOP0546189219000560`.
- 57133 (org 1115): aluguel de 2022-10-21 para MOREIA MANUTENÇÃO (cli 3163).
- 79809 (org 1122): SA em 2022-10-25 para Tauá (cli 3889); local ALUGADO.
- **Recomendação:** não recriar. Se for a mesma máquina, um dos dois aluguéis é
  falso. Decidir qual cliente está com o monitor e unificar as cópias na
  deduplicação.

### 50357 — máquina distinta (a confirmar) / possível uso interno
- 58906 (org 1115): TRANSFORMADOR 2000VA. SA em 2023-08-01 para Maranguape;
  local ALUGADO.
- 80067 (org 1122): TRANSFORMADOR 2000VA. Aluguel de 2022-11-16 para "TÉCNICO
  ALUCOM PAULO RUBENS" (cli 3847), sem devolução. Transformador não tem serial.
- **Recomendação:** validar se é locação real ou **uso interno**. Se locação,
  recriar avulso em 2022-11-16 para customer 2113 / address 5065, org 1122. Se
  uso interno, manter DISP e ajustar o status.

### 54713 — forte indício de cadastro triplicado
- 123671, 123680 e 124648 são MULTIFUNCIONAL KYOCERA M2040DN com o **mesmo
  serial** `VR92804859` (o serial aparece até no nome das três).
- 123671 (org 1122): aluguel de 2023-10-09 para MOREIA LOCAÇÃO (cli 3605).
- 123680 (org 1115): SA em 2026-06-22 para SEMIT (contrato 13); local ALUGADO;
  manutenção aberta no legado em 2026-07-27.
- 124648 (org 1115): SA em 2026-07-29 para Tauá (contrato 64); local ALUGADO.
- **Recomendação:** não recriar. Três aluguéis abertos para o mesmo serial é
  inconsistência a resolver no negócio antes de qualquer movimento. Deduplicar
  as três cópias.

## Proposta de correção (após validação)

1. **Recriar aluguel** somente para 6521 e 46187 (e 50357 se for locação).
   Movimento avulso (tipo 7), na data e cliente do legado/Parquet, com o
   `address_id` do de/para. Sem contrato, sem consumo de saldo.
2. **Não recriar** para 3639 (cadastro `NAO LOCALIZADO`), 48439 e 54713
   (serial repetido). Resolver cadastro/dedup primeiro.
3. **Renumeração de tombo:** só faz sentido para máquinas fisicamente distintas
   (3639, 6521, 46187). Exige confirmar qual unidade carrega a etiqueta física
   original; o sistema não deve escolher sozinho. Registrar em
   `equipamentos_retombo`.
4. **Correção durável no migrador:** trocar a chave do ALUGUEL de `tombo` para
   `equipamento_id` (ou aplicar allowlist explícita), para o rerun não voltar a
   perder o aluguel da segunda cópia. Não usar UPDATE manual no banco.

## Decisão pendente do negócio

Para cada tombo: **(a)** são máquinas físicas distintas ou **(b)** cadastro
repetido da mesma máquina?

- Se **(a)**: completar o aluguel da cópia que ficou DISP e renumerar uma das
  cópias.
- Se **(b)**: manter a cópia com o aluguel real, descartar a outra na
  deduplicação e não criar movimento.

Casos que já têm recomendação forte: **48439 e 54713** (serial idêntico) →
provável **(b)**; **3639, 6521, 46187** (tipo/nome diferentes) → provável
**(a)**; **50357** → depende de ser locação ou uso interno.

## Estado

**Somente documentação.** Nenhuma decisão foi aprovada e nada foi alterado no
banco ou no migrador. O `tombos6_decisoes.csv` é um template: as linhas
`recriar_aluguel` / `deduplicar` são recomendações, não ordens de execução.

O dry-run apenas valida IDs e imprime o plano:

```
.venv/bin/python /tmp/opencode/corrigir_tombos6_dryrun.py --sql
```

Saída atual: `✅ Todas as linhas passaram na validação. Nada foi gravado.`

Quando o negócio decidir, o caminho é: preencher o CSV de decisões → rodar o
dry-run → implementar a correção no migrador (chave por `equipamento_id` ou
allowlist) → rerodar a esteira. Sem UPDATE manual.

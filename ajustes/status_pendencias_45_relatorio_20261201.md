# Divergências de status — 45 pendências finais (01/12/2026)

Fechamento da investigação das 104 pendências (causas F `sem_movimento_novo` + G `revisar`)
do comparador `comparar_status_equipamentos.py`.

- 59 já explicadas na etapa anterior: o equipamento tem registro no JSON do delta
  04–12/11 e o `status_id` de produção **coincide** com o local.
- 45 restantes (sem registro no delta): analisadas aqui, cruzando
  `aluguel_legado` × `controle-interno` × `prod_14_11` (referência secundária)
  e o Parquet `MIGRACAO_20261201_1344.parquet`.

## Resultado por veredito

| Veredito | Qtd | Leitura |
|---|---|---|
| `A_OK_PROD_CONFIRMA` | 18 | status do id confere com produção; unidade física (tombo) idêntica |
| `D_COPIA_DUPLICADA_NAO_MIGRADA` | 12 | id confere com produção; a cópia duplicada do tombo não foi migrada (esperado) |
| `B_STATUS_NA_OUTRA_COPIA` | 9 | produção mantém o status na **outra cópia** do tombo; unidade igual |
| `C_ALUGADO_A_MAIS_NA_UNIDADE` | 6 | local tem 1 ALUGADO a mais que produção no mesmo tombo |

Nenhum caso de movimento perdido, equipamento sem status ou divergência de
unidade física inexplicada. Nos 45, o status local é rastreável a um movimento
ou a uma manutenção do legado.

## B — status gravado na outra cópia do tombo (9)

7 de `ALUGADO→DISPONÍVEL` e 2 de `ALUGADO→MANUTENÇÃO`. O tombo tem 2 cópias
ativas (id legado preservado em `equipments.id`); o local gravou o status em
uma cópia e produção na outra. A unidade física tem o mesmo status nas duas
bases (`DISPONIVEL,ALUGADO` ou `DISPONIVEL,MANUTENCAO` em ambas).

| id | tombo | par | local | prod |
|---|---|---|---|---|
| 80532 | 44959 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 55526 | 46655 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 81295 | 48313 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 123673 | 54709 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 143111 | 58728 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 133766 | 68799 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 143639 | 79897 | ALUGADO→DISPONÍVEL | DISPONÍVEL | ALUGADO |
| 137897 | 74064 | ALUGADO→MANUTENÇÃO | MANUTENÇÃO | DISPONÍVEL |
| 137898 | 74065 | ALUGADO→MANUTENÇÃO | MANUTENÇÃO | DISPONÍVEL |

Origem: tombo repetido. Nos 7 de aluguel, o Parquet traz as duas cópias; a
priorização do legado escolhe a cópia com o movimento mais recente para a
representação do tombo e a outra fica no status padrão (DISPONÍVEL). Nos 2 de
manutenção, a manutenção pertence à cópia duplicada que **não** foi migrada e
`migracao_manutencao._resolver_equipamento` cai no fallback por tombo, gravando
o status 6 na cópia sobrevivente.

Conclusão: decisão de representação da cópia, não perda de dado. Entra na fila
de deduplicação de tombos (`ajustes/duplicados_pendentes_pos_migracao.csv`).

## C — tombo com 2 aluguéis simultâneos (6)

Nos 6 tombos o legado tem **dois aluguéis em aberto, com clientes diferentes**,
e o Parquet de 01/12 lista um cliente para **cada** cópia — indício de duas
máquinas físicas compartilhando o mesmo número de tombo. Comparando com a
produção (que consolidou em 0 ou 1 aluguel), o local fica com um ALUGADO a
mais; comparando com o legado, em 5 casos falta o aluguel da outra cópia.

| id | tombo | cópias local | cópias prod | último movimento legado |
|---|---|---|---|---|
| 3639 | 3639 | DISP, ALUGADO | DISP, DISP | Subst. Alugado 2022-05-17 |
| 6521 | 6521 | DISP, ALUGADO | DISP, DISP | Subst. Alugado 2022-02-04 |
| 80538 | 46187 | DISP, ALUGADO | DISP, DISP | Subst. Alugado 2023-01-03 |
| 57133 | 48439 | DISP, ALUGADO | DISP, DISP | Subst. Alugado 2022-10-25 |
| 80067 | 50357 | DISP, ALUGADO | DISP, DISP | Subst. Alugado 2023-08-01 |
| 123671 | 54713 | DISP, ALUGADO, ALUGADO | DISP, DISP, ALUGADO | Subst. Alugado 2026-07-29 |

Requer validação de negócio: o mesmo tombo tem histórico de aluguel em mais de
uma cópia, com clientes distintos. Em 54713 há evidência forte de duas máquinas
(contratos 13 e 64 diferentes no Parquet) — o local está correto e
`prod_14_11` está desatualizado em 123680. Dossiê completo por tombo em
`ajustes/tombos_duplicados_6_dossie.md`.

## A/D — sem ação

- 12 `ALUGADO→MANUTENÇÃO`: o id tem status 6 idêntico em produção. O legado tem
  simultaneamente uma cópia `situacao_id=3` (manutenção) e a cópia migrada
  `situacao_id=1`; o status 6 está correto para a unidade.
- 18 `ALUGADO→DISPONÍVEL` (inclui os 4 tombos 57756–57759 sem movimento, com
  produção também DISPONÍVEL): a `situacao_id=1` do legado está defasada na
  cópia duplicada; o local reflete o último movimento.

## Artefatos

- `ajustes/status_pendencias_45_veredito_20261201.csv` — 45 linhas com status
  local, status de produção, cópias por tombo, último movimento legado e veredito.
- `ajustes/status_divergencias_pendencias_20261201.csv` — 104 pendências (F+G).
- `ajustes/status_divergencias_analise_20261201.csv` — 1.362 divergências classificadas.

Nada foi alterado no banco.

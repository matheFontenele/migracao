# Ajustes pós-migração

## Backfill `equipments.last_movement_item_customer_id`

A coluna guarda `movement_items.id` (não id de cliente). Após a carga de
movimentos, preenche o último item elegível por equipamento (tipos 1, 2, 4, 7),
sem sobrescrever valores existentes. É idempotente e roda por lotes.

```bash
# dry-run local
python ajustes_pos_migracao/backfill_last_movement_item.py

# aplicar local
python ajustes_pos_migracao/backfill_last_movement_item.py \
    --destino local --apply --confirmar LOCAL-REFATORADO

# produção
python ajustes_pos_migracao/backfill_last_movement_item.py \
    --destino producao --apply --confirmar PRODUCAO
```

Caso especial de DEVOLUÇÃO (tipo 3) no `status_id=10`: fica fora por padrão
(regra do `Equipment::booted`). Para incluir, use
`--incluir-devolucao-status10`. A esteira (`run_migracao_completa.sh`) roda o
backfill após a etapa 3 e novamente após o delta (etapa 6).

## Backfill `shipment_movements` (envio x movimento)

O delta levava `shipments` e `shipment_items`, mas não o vínculo com o
movimento: na produção essa linha nasce com `created_at` nulo, então a extração
por janela a perdia. O extrator já foi corrigido; para os envios que chegaram
sem o elo, este backfill deriva o par dos próprios itens do envio
(`shipment_items` → `movement_items`) — é o que reproduz exatamente a produção
(41.885 vínculos reais x 41.886 pares derivados, diferença de um item que a
própria produção não vinculou). Só insere pares ausentes e preserva vínculos
com `deleted_at`; rodar de novo não duplica nada.

```bash
python backfill_shipment_movements.py                    # audita e grava o CSV
python backfill_shipment_movements.py --apply            # aplica os pares ausentes
python backfill_shipment_movements.py --export-sql /tmp/opencode/backfill_shipment_movements.sql
```

A esteira executa esse backfill na etapa `6c`, logo após o delta, e grava a
auditoria em `ajustes/delta_apply_<TS>/shipment_movements_audit.csv`.

## Aluguel avulso CO Brasil

Executar a partir da raiz do repositório:

```bash
python ajustes_pos_migracao/aluguel_co_brasil.py
```

O script pergunta o destino: **refatorado local** ou **refatorado produção**. A opção local exige `LOCAL_DB_HOST`, `LOCAL_DB_PORT`, `LOCAL_DB_USER` e `LOCAL_DB_PASS`, sem fallback, e conecta exclusivamente ao banco `controle-interno`. Configure esse perfil para apontar à instância de teste local real. Um endereço `localhost` com porta SSH encaminhada ainda pode chegar à produção; não reutilize o endpoint do túnel no perfil local, a menos que sua intenção seja acessar produção (nesse caso escolha explicitamente a opção de produção). O runner exibe endpoint e identidade retornada pelo servidor (`DATABASE()`, `@@hostname`, `@@port`) antes de qualquer gravação.

Para produção, configure previamente `PROD_DB_HOST`, `PROD_DB_PORT`, `PROD_DB_USER` e `PROD_DB_PASS` no ambiente do terminal/servidor. `PROD_DB_NAME` é opcional e, se informado, precisa ser exatamente `controle-interno`; não há fallback para a conexão local ou legado. Não grave credenciais neste repositório. A função `config.database.obter_engine_producao()` cria essa conexão apenas quando explicitamente chamada.

O script usa `docs/co_brasil.csv`, mostra o resumo e gera uma prévia em `/tmp/opencode/aluguel-co-brasil/preview_aluguel_co_brasil.csv`. A organização da operação é fixada em `1115` para service orders, movements e `movement_items.new_organization_id`, independentemente da organização do cadastro do cliente. A gravação só acontece depois de digitar exatamente `CONFIRMO LOCAL-REFATORADO` ou `CONFIRMO PRODUCAO`, conforme o destino escolhido. Revise endpoint, identidade do servidor e prévia antes de confirmar: a aplicação cria movimentos de aluguel e atualiza equipamentos. Execuções com linhas ignoradas ou erros são bloqueadas. Não conecta nem grava nada apenas ao importar o módulo.

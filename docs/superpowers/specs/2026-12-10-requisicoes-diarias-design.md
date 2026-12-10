# Requisições diárias (skip-existing) — design

Data: 2026-12-10 · Tamanho: mudança pequena

## Intent / why
As requisições 2026 passam a ser atualizadas diariamente. A cada dia cai um
arquivo novo (`docs/requisicoes2026.csv`); o importador deve **pular requisição
que já existe** e **criar apenas as novas**, seguindo as mesmas regras atuais.

## Goals
- Detectar "já existe" pelo **número da requisição** (`Coluna 2`), hoje gravado
  em `service_orders.details` como `Req {numero}: {status}`.
- Criar no banco só as requisições ausentes, com a cadeia atual
  (`service_orders` + `service_order_items` + `movements`/`movement_items`).
- Manter dry-run como padrão e as flags `--force`/`--replace`.

## Non-goals
- Não **atualizar** requisições existentes (mesmo se o `Req` mudou: era
  "Separado", agora outro status).
- Não alterar regras de negócio (clientes/estoque, organização, insumo,
  substituição, numeração de protocolo).
- Não mudar tabelas/colunas nem o `MARCADOR`.

## Anti-goals
- Duplicar requisições já importadas.
- Trocar o `MARCADOR` (quebraria o reconhecimento das já gravadas).

## Approaches
- **(A) escolhido** — ler o nº de `service_orders.details` e pular. Sem mudança
  de schema; diff pequeno; usa o que o módulo já persiste.
- **(B) descartado** — mapa/coluna dedicada (`legacy_requisicao_map`). Mais
  limpo, porém exige schema novo + backfill dos 141 já gravados; sem ganho agora.

## Design (o que muda)
Em `movimentos/migracao_requisicoes_2026.py`:
1. `ARQUIVO_FONTE` -> `docs/requisicoes2026.csv` (arquivo antigo foi removido).
2. Novo helper `numeros_do_details(details)` (puro) e
   `numeros_requisicoes_existentes(conn)`: lê `service_orders.details` das linhas
   com o `MARCADOR` e extrai **todos** os nºs do segmento `Req ...`
   (ex.: `Req 461: Separado / 462: Parcial` -> {461, 462}).
3. `preparar(..., ignorar_requisicoes: set[str] | None = None)`: após montar as
   `linhas` e **antes** de `agrupar`, descarta as linhas cujo `numero` esteja em
   `ignorar_requisicoes`, e remove essas linhas da auditoria. **Filtro por linha**
   (não por cabeçalho): `agrupar()` não usa `numero` na chave, então uma mesma
   `Cabecalho` pode juntar 2+ requisições (19 casos no arquivo) — filtrar por
   cabeçalho perderia as novas que dividem cabeçalho com existentes.
4. Em `main()`, substituir o bloqueio "tudo-ou-nada" por: calcular o set de
   nºs existentes e passá-lo a `preparar`; se nenhum cabeçalho sobrar, informar
   e sair sem gravar. `--force`/`--replace` desativam o filtro. `MARCADOR`
   inalterado.
5. `--arquivo` continua permitindo outro caminho.

Números reais (medidos): 609 requisições no arquivo, **114 já existentes** (todas
presentes no novo, 0 órfãs), **495 novas**.

## Decisões do autor (revisáveis)
- Chave = `Coluna 2` (só o número), alinhada à gravação atual do `details`.
  Ressalva: 5 requisições têm `Coluna 2` com mais de um `Ofício`; refinar para
  `Coluna 2 + Ofício` se der colisão.
- Requisição com `Coluna 2` vazio não casa com nada -> seria recriada. Fica
  registrado na auditoria; tratar depois se aparecer.

## Mapa mudança -> código
- `main()` (l. ~1953-2014): trocar o gate de `existentes` por filtragem skip.
- `detalhes_cabecalho` (l. ~1063): fonte do formato do número no `details`.
- `Cabecalho.numero` (l. ~983/1351): chave por requisição.

## Verificação
- `--dry-run` sobre o arquivo novo: reporta "503 novas, 106 já existentes".
- Rodada 2 seguida: "0 novas" (idempotente).
- `verificar_requisicoes_2026.py` e os testes `test_requisicoes_*`.

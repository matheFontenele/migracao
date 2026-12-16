"""Backfill de ``movement_items`` para o lado DEVOLVIDO das substituições.

Contexto
--------
No refatorado uma substituição é UM movimento só:

- ``movement_items``        = substituto ENVIADO;
- ``service_order_items``   = equipamento SUBSTITUÍDO/DEVOLVIDO.

``equipments.last_movement_item_customer_id`` (LMCI) é derivado apenas de
``movement_items`` (``Equipment::booted``). Quando o movimento mais recente de um
equipamento foi uma substituição em que ele era o lado DEVOLVIDO, não há
``movement_items`` para ele -> o LMCI aponta para um movimento antigo e os
relatórios mostram o cliente errado.

Este script faz duas fases, ambas idempotentes e dry-run por padrão:

Fase 1 — insere o ``movement_items`` que falta para o lado devolvido (só o mais
recente por equipamento, e só se não houver ``movement_items`` posterior para o
equipamento). Espelha o branch "só devolução" de
``movimentos/migracao_substituicao.py`` (``movement_type_id=3`` DEVOLUÇÃO,
``operation_type='DEVOLUÇÃO'``, ``status_id=3``).

Fase 2 — recalcula o LMCI dos equipamentos tocados, com a MESMA regra do
observer (``app/Models/Equipment.php``): último ``movement_items`` ativo em
movimento ativo com ``recipient_customer_id`` não nulo, tipo IN (1,2,3,4,7),
ordenado por ``movements.movement_date DESC, movement_items.id DESC``.

Segurança:
- dry-run por padrão; gravar exige ``--apply`` e a frase de confirmação;
- identidade ``SELECT DATABASE()`` precisa ser ``controle-interno``;
- ``created_at``/``updated_at`` = ``movements.created_at`` (fallback
  ``movement_date``), NUNCA ``now()``: preserva a ordem histórica por id;
- antes de gravar: backup dos LMCIs afetados em ``equipments_lmci_bkp_<data>``
  e dos ids inseridos em ``movement_items_bkp_subst_<data>`` (rollback);
- idempotente: reexecutar insere 0 e não muda nenhum LMCI.

Uso:
    # dry-run local (LOCAL_DB_*)
    python ajustes_pos_migracao/backfill_movement_items_substituicao.py --destino local

    # aplicar local
    python ajustes_pos_migracao/backfill_movement_items_substituicao.py \\
        --destino local --apply --confirmar "CONFIRMO LOCAL-REFATORADO"
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import bindparam, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ajustes_pos_migracao.backfill_last_movement_item import (  # noqa: E402
    FASES,
    conectar,
    identidade,
)

LOTE_PADRAO = 5000
TIPOS_LMCI = '1, 2, 3, 4, 7'          # ALUGUEL, SUBSTITUIÇÃO, DEVOLUÇÃO, RESERVA, AVULSO
MOVIMENTO_DEVOLUCAO = 3
STATUS_DEVOLUCAO = 3
TOMBOS_CONHECIDOS = (77833, 68582, 80449, 68285)


# ---------------------------------------------------------------------------
# Consultas
# ---------------------------------------------------------------------------
# CTE compartilhada: um candidato por equipamento (o mais recente que falta).
_CANDIDATOS = f"""
    WITH candidatos AS (
        SELECT m.id AS movement_id,
               soi.id AS soi_id,
               soi.equipment_id,
               COALESCE(soi.alias, e.name) AS alias,
               m.organization_id AS org_id,
               COALESCE(m.created_at, m.movement_date) AS ts,
               m.number AS movement_number,
               m.movement_date,
               m.recipient_customer_id,
               ROW_NUMBER() OVER (
                   PARTITION BY soi.equipment_id
                   ORDER BY m.movement_date DESC, m.id DESC, soi.id DESC
               ) AS rn
        FROM movements m
        JOIN service_orders so ON so.id = m.service_order_id
        JOIN service_order_items soi ON soi.service_order_id = so.id
        JOIN equipments e ON e.id = soi.equipment_id
        WHERE m.details LIKE 'Substitui%Legado%'
          AND m.deleted_at IS NULL
          AND soi.equipment_id IS NOT NULL
          AND soi.deleted_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM movement_items mi
              WHERE mi.movement_id = m.id
                AND mi.equipment_id = soi.equipment_id
                AND mi.deleted_at IS NULL
          )
          AND NOT EXISTS (
              SELECT 1 FROM movement_items mi2
              JOIN movements m2 ON m2.id = mi2.movement_id
              WHERE mi2.equipment_id = soi.equipment_id
                AND mi2.deleted_at IS NULL
                AND m2.deleted_at IS NULL
                AND m2.movement_date > m.movement_date
          )
    )
"""

_CAMPOS = ('movement_id, soi_id, equipment_id, alias, org_id, ts, '
           'movement_number, movement_date, recipient_customer_id')

_SQL_CANDIDATOS = text(
    _CANDIDATOS
    + f'SELECT {_CAMPOS} FROM candidatos WHERE rn = 1 '
      'ORDER BY equipment_id LIMIT :limite'
)

_SQL_EQUIPAMENTOS = text(
    _CANDIDATOS
    + 'SELECT DISTINCT equipment_id FROM candidatos WHERE rn = 1 '
      'ORDER BY equipment_id'
)

# Simulação do LMCI pós-Fase 1 (o item novo sempre tem id > itens existentes,
# logo vence empates por data). Não grava nada.
_SQL_SIMULAR_LMCI = text(
    _CANDIDATOS
    + f"""
    SELECT c.equipment_id, e.number, e.last_movement_item_customer_id AS lmci_atual,
           c.movement_id, c.movement_number, c.movement_date,
           c.recipient_customer_id, u.mi_id AS ultimo_id,
           u.movement_date AS ultimo_data,
           CASE
             WHEN e.deleted_at IS NOT NULL THEN 0
             WHEN c.recipient_customer_id IS NOT NULL
                  AND (u.mi_id IS NULL OR c.movement_date >= u.movement_date)
               THEN 1
             WHEN u.mi_id IS NOT NULL
                  AND (e.last_movement_item_customer_id IS NULL
                       OR e.last_movement_item_customer_id <> u.mi_id)
               THEN 1
             ELSE 0
           END AS lmci_muda
    FROM (SELECT * FROM candidatos WHERE rn = 1) c
    JOIN equipments e ON e.id = c.equipment_id
    LEFT JOIN (
        SELECT equipment_id, mi_id, movement_date FROM (
            SELECT mi.equipment_id, mi.id AS mi_id, m.movement_date,
                   ROW_NUMBER() OVER (
                       PARTITION BY mi.equipment_id
                       ORDER BY m.movement_date DESC, mi.id DESC
                   ) AS rn2
            FROM movement_items mi
            JOIN movements m ON m.id = mi.movement_id
            WHERE mi.deleted_at IS NULL AND m.deleted_at IS NULL
              AND m.recipient_customer_id IS NOT NULL
              AND mi.movement_type_id IN ({TIPOS_LMCI})
              AND mi.equipment_id IN (SELECT equipment_id FROM candidatos WHERE rn = 1)
        ) y WHERE rn2 = 1
    ) u ON u.equipment_id = c.equipment_id
    """
)

_SQL_INSERIR = text("""
    INSERT INTO movement_items
      (movement_id, movement_type_id, service_order_item_id, equipment_id, extra_id,
       status_id, product_item_id, alias, old_organization_id, new_organization_id,
       operation_type, confirmed_at, confirmed_by, created_at, updated_at, deleted_at)
    SELECT :movement_id, 3, :soi_id, :equipment_id, NULL,
           3, NULL, :alias, NULL, :org_id,
           'DEVOLUÇÃO', NULL, NULL, :ts, :ts, NULL
    FROM DUAL
    WHERE NOT EXISTS (
        SELECT 1 FROM movement_items mi
        WHERE mi.movement_id = :movement_id
          AND mi.equipment_id = :equipment_id
          AND mi.deleted_at IS NULL
    )
""")

_SQL_RECALC = text(f"""
    UPDATE equipments e
    JOIN (
        SELECT mi.equipment_id, mi.id AS mi_id,
               ROW_NUMBER() OVER (
                   PARTITION BY mi.equipment_id
                   ORDER BY m.movement_date DESC, mi.id DESC
               ) AS rn
        FROM movement_items mi
        JOIN movements m ON m.id = mi.movement_id
        WHERE mi.deleted_at IS NULL AND m.deleted_at IS NULL
          AND m.recipient_customer_id IS NOT NULL
          AND mi.movement_type_id IN ({TIPOS_LMCI})
          AND mi.equipment_id IN :ids
    ) u ON u.equipment_id = e.id AND u.rn = 1
    SET e.last_movement_item_customer_id = u.mi_id,
        e.updated_at = CURRENT_TIMESTAMP
    WHERE e.deleted_at IS NULL
      AND (e.last_movement_item_customer_id IS NULL
           OR e.last_movement_item_customer_id <> u.mi_id)
""").bindparams(bindparam('ids', expanding=True))


def _chunk(lista, tamanho):
    for i in range(0, len(lista), tamanho):
        yield lista[i:i + tamanho]


def contar_status8_nao_devolucao(conn) -> int:
    """Métrica do problema: equipamentos status 8 cujo LMCI não é DEVOLUÇÃO."""
    return int(conn.execute(text("""
        SELECT COUNT(*)
        FROM equipments e
        JOIN movement_items mi ON mi.id = e.last_movement_item_customer_id
        WHERE e.status_id = 8
          AND e.deleted_at IS NULL
          AND (mi.operation_type IS NULL OR mi.operation_type <> 'DEVOLUÇÃO')
    """)).scalar() or 0)


def listar_candidatos(conn, limite: int) -> list[dict]:
    return [dict(r._mapping)
            for r in conn.execute(_SQL_CANDIDATOS, {'limite': limite})]


def simular_lmci(conn) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(_SQL_SIMULAR_LMCI)]


def validar_tombos(conn, tombos) -> list[dict]:
    sql = text("""
        SELECT e.number AS tombo,
               e.last_movement_item_customer_id AS lmci,
               mi.movement_id, m.number AS movement_number, m.movement_date,
               sub.movement_number AS latest_subst_number,
               sub.movement_date AS latest_subst_date
        FROM equipments e
        LEFT JOIN movement_items mi ON mi.id = e.last_movement_item_customer_id
        LEFT JOIN movements m ON m.id = mi.movement_id
        LEFT JOIN (
            SELECT a.equipment_id, a.movement_number, a.movement_date FROM (
                SELECT soi.equipment_id, m2.number AS movement_number, m2.movement_date,
                       ROW_NUMBER() OVER (
                           PARTITION BY soi.equipment_id
                           ORDER BY m2.movement_date DESC, m2.id DESC, soi.id DESC
                       ) AS rn
                FROM movements m2
                JOIN service_orders so ON so.id = m2.service_order_id
                JOIN service_order_items soi ON soi.service_order_id = so.id
                WHERE m2.details LIKE 'Substitui%Legado%'
                  AND m2.deleted_at IS NULL
                  AND soi.equipment_id IS NOT NULL
                  AND soi.deleted_at IS NULL
            ) a WHERE a.rn = 1
        ) sub ON sub.equipment_id = e.id
        WHERE e.number IN :tombos
        ORDER BY e.number
    """).bindparams(bindparam('tombos', expanding=True))
    return [dict(r._mapping)
            for r in conn.execute(sql, {'tombos': tuple(tombos)})]


def contar_duplicados(conn, ids) -> int:
    """Quantos pares (movement_id, equipment_id) ativos se repetem."""
    sql = text("""
        SELECT COUNT(*) FROM (
            SELECT mi.movement_id, mi.equipment_id
            FROM movement_items mi
            WHERE mi.deleted_at IS NULL
              AND mi.equipment_id IS NOT NULL
              AND (mi.movement_id, mi.equipment_id) IN (
                  SELECT movement_id, equipment_id FROM movement_items
                  WHERE id IN :ids
              )
            GROUP BY mi.movement_id, mi.equipment_id
            HAVING COUNT(*) > 1
        ) d
    """).bindparams(bindparam('ids', expanding=True))
    return int(conn.execute(sql, {'ids': tuple(ids)}).scalar() or 0)


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
def preparar_backups(engine, equipment_ids, lote):
    hoje = datetime.now().strftime('%Y%m%d')
    t_lmci = f'equipments_lmci_bkp_{hoje}'
    t_mi = f'movement_items_bkp_subst_{hoje}'
    with engine.begin() as conn:
        conn.execute(text(
            f'CREATE TABLE IF NOT EXISTS {t_lmci} ('
            ' equipment_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,'
            ' old_lmci BIGINT UNSIGNED NULL)'))
        conn.execute(text(
            f'CREATE TABLE IF NOT EXISTS {t_mi} ('
            ' inserted_id BIGINT UNSIGNED NOT NULL PRIMARY KEY)'))
        for pedaco in _chunk(equipment_ids, lote):
            conn.execute(
                text(f'INSERT IGNORE INTO {t_lmci} (equipment_id, old_lmci) '
                     'SELECT e.id, e.last_movement_item_customer_id '
                     'FROM equipments e WHERE e.id IN :ids')
                .bindparams(bindparam('ids', expanding=True)),
                {'ids': tuple(pedaco)})
    return t_lmci, t_mi


def _dump(relatorio, caminho):
    if not caminho:
        return
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2,
                                  default=str), encoding='utf-8')
    print(f'Relatorio: {destino}')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse(argv):
    parser = argparse.ArgumentParser(
        description='Insere movement_items faltantes do lado devolvido das '
                    'substituições e recalcula o LMCI dos equipamentos afetados.')
    parser.add_argument('--destino', choices=('local', 'producao'),
                        default='local', help='banco alvo (padrão: local)')
    parser.add_argument('--apply', action='store_true',
                        help='grava as alterações (padrão: dry-run)')
    parser.add_argument('--confirmar', default='',
                        help='frase de confirmação: CONFIRMO LOCAL-REFATORADO '
                             'ou CONFIRMO PRODUCAO')
    parser.add_argument('--lote', type=int, default=LOTE_PADRAO,
                        help=f'linhas por transação (padrão: {LOTE_PADRAO})')
    parser.add_argument('--json', default='',
                        help='grava o relatório JSON no caminho informado')
    return parser.parse_args(argv)


def executar(args) -> int:
    engine = conectar(args.destino)
    relatorio = {'destino': args.destino}
    try:
        with engine.connect() as conn:
            database, host, port = identidade(conn)
            print(f'Destino: {args.destino} | DATABASE()={database!r} '
                  f'| @@hostname={host!r} | @@port={port}')
            relatorio['identidade'] = {'database': database, 'host': host,
                                       'port': port}

            antes_status8 = contar_status8_nao_devolucao(conn)
            tombos_antes = validar_tombos(conn, TOMBOS_CONHECIDOS)
            candidatos = simular_lmci(conn)
            mudam = [c for c in candidatos if c['lmci_muda']]

            print(f'\nFase 1: {len(candidatos)} movement_items seriam inseridos '
                  f'(lado devolvido de substituições).')
            print(f'Fase 2: {len(mudam)} LMCIs mudariam.')
            print(f'Status 8 sem DEVOLUÇÃO (antes): {antes_status8}')
            print('Amostra candidatos:')
            for c in candidatos[:5]:
                print('  ', {k: c[k] for k in ('equipment_id', 'movement_id',
                                                'movement_number',
                                                'movement_date')})
            for t in tombos_antes:
                print(f"  tombo {t['tombo']}: LMCI atual={t['lmci']} "
                      f"(movimento {t['movement_number']} em {t['movement_date']})")
            relatorio['antes'] = {
                'status8_nao_devolucao': antes_status8,
                'tombos': tombos_antes,
                'inserir': len(candidatos),
                'lmci_mudam': len(mudam),
                'amostra': candidatos[:5],
            }

            if not args.apply:
                print('\nDRY-RUN: nada foi gravado. Use --apply para gravar.')
                _dump(relatorio, args.json)
                return 0

            if args.confirmar != FASES[args.destino]:
                raise ValueError(
                    f'Confirmação inválida para {args.destino}. '
                    f'Use --confirmar "{FASES[args.destino]}".')

        with engine.connect() as conn:
            equipment_ids = [r[0] for r in conn.execute(_SQL_EQUIPAMENTOS).all()]
        t_lmci, t_mi = preparar_backups(engine, equipment_ids, args.lote)
        print(f'\nBackups: {t_lmci}, {t_mi} '
              f'({len(equipment_ids)} equipamentos).')

        total_inseridos = 0
        total_lmci = 0
        ids_inseridos = []
        while True:
            with engine.begin() as conn:
                lote = listar_candidatos(conn, args.lote)
                if not lote:
                    break
                max_id = int(conn.execute(
                    text('SELECT COALESCE(MAX(id), 0) FROM movement_items')
                ).scalar())
                pares = {(c['movement_id'], c['equipment_id']) for c in lote}
                conn.execute(_SQL_INSERIR, lote)
                novas = [dict(r._mapping) for r in conn.execute(
                    text('SELECT id, movement_id, equipment_id FROM movement_items '
                         'WHERE id > :max_id AND deleted_at IS NULL'),
                    {'max_id': max_id})]
                inseridos = [r for r in novas
                             if (r['movement_id'], r['equipment_id']) in pares]
                if not inseridos:
                    raise ValueError(
                        'Nenhum movement_item inserido no lote; abortando para '
                        'evitar loop.')
                if inseridos:
                    conn.execute(
                        text(f'INSERT IGNORE INTO {t_mi} (inserted_id) VALUES '
                             '(:id)'),
                        [{'id': r['id']} for r in inseridos])
                afetados = sorted({c['equipment_id'] for c in lote})
                tocados = 0
                for pedaco in _chunk(afetados, args.lote):
                    tocados += conn.execute(_SQL_RECALC, {'ids': pedaco}).rowcount or 0
            total_inseridos += len(inseridos)
            total_lmci += tocados
            ids_inseridos.extend(r['id'] for r in inseridos)
            print(f'  lote: {len(lote)} candidatos, {len(inseridos)} inseridos, '
                  f'{tocados} LMCIs (total {total_inseridos}/{total_lmci})')

        with engine.connect() as conn:
            duplicados = contar_duplicados(conn, ids_inseridos) if ids_inseridos else 0
            tombos_depois = validar_tombos(conn, TOMBOS_CONHECIDOS)
            depois_status8 = contar_status8_nao_devolucao(conn)

            print(f'\nAplicado: {total_inseridos} inseridos, '
                  f'{total_lmci} LMCIs atualizados. Duplicados ativos: {duplicados}')
            print(f'Status 8 sem DEVOLUÇÃO (depois): {depois_status8} '
                  f'(antes {antes_status8})')
            print('Validação dos 4 tombos:')
            ok = True
            for t in tombos_depois:
                bate = (t['latest_subst_date'] is None
                        or (t['movement_date'] is not None
                            and t['movement_date'] >= t['latest_subst_date']))
                ok = ok and bate
                print(f"  tombo {t['tombo']}: LMCI={t['lmci']} "
                      f"(movimento {t['movement_number']} em {t['movement_date']}) "
                      f"| ultima substituicao {t['latest_subst_number']} em "
                      f"{t['latest_subst_date']} -> {'OK' if bate else 'FALHA'}")

            relatorio['aplicacao'] = {
                'inseridos': total_inseridos,
                'lmci_atualizados': total_lmci,
                'duplicados': duplicados,
                'tabela_backup_lmci': t_lmci,
                'tabela_backup_items': t_mi,
                'ids_inseridos': ids_inseridos,
                'status8_nao_devolucao': depois_status8,
                'tombos': tombos_depois,
            }
            _dump(relatorio, args.json)

            if duplicados:
                raise ValueError('Integridade violada: pares (movement_id, '
                                 'equipment_id) duplicados.')
            if not ok:
                raise ValueError('Validação dos tombos falhou.')
        return 0
    finally:
        engine.dispose()


def main(argv=None) -> int:
    args = _parse(argv)
    try:
        return executar(args)
    except (ValueError, EOFError) as erro:
        print(f'ERRO: {erro}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

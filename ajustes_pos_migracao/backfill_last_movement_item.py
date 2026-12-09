"""Backfill de ``equipments.last_movement_item_customer_id``.

Apesar do nome, a coluna guarda ``movement_items.id`` (não id de cliente): a
tela deriva o cliente via ``lastMovementItemOnCustomer?->movement?->recipient_customer``.

Espelha a regra de ``Equipment::booted``: o último ``movement_item`` do
equipamento em movimento não deletado, com ``movement_type_id`` em
``(ALUGUEL=1, SUBSTITUIÇÃO=2, RESERVA=4, AVULSO=7)``, ordenado por
``created_at DESC, id DESC``.

Regras de segurança:
- só preenche quando ``last_movement_item_customer_id IS NULL`` (nunca sobrescreve);
- grava ``movement_items.id``, nunca ``recipient_customer_id``;
- exige ``movement_items.deleted_at IS NULL`` e ``movements.deleted_at IS NULL``;
- ignora ``movement_items.equipment_id IS NULL``;
- não altera ``status_id``, ``address_id`` nem ``quantity``;
- idempotente: reexecutar não muda o que já foi preenchido;
- dry-run por padrão; gravar exige ``--apply`` e a frase de confirmação.

Caso especial (opt-in): ``--incluir-devolucao-status10`` considera também
``DEVOLUÇÃO=3`` para equipamentos em ``status_id=10`` (AGUARDANDO CARREGAMENTO),
que a regra original da aplicação exclui. Desligado por padrão.

Uso:
    # dry-run local (controle-interno em DB_HOST/DB_PORT ou LOCAL_DB_*)
    python ajustes_pos_migracao/backfill_last_movement_item.py

    # aplicar local
    python ajustes_pos_migracao/backfill_last_movement_item.py \\
        --destino local --apply --confirmar LOCAL-REFATORADO

    # produção (PROD_DB_*)
    python ajustes_pos_migracao/backfill_last_movement_item.py \\
        --destino producao --apply --confirmar PRODUCAO
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import bindparam, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.database import (  # noqa: E402
    obter_engine_local_refatorado,
    obter_engine_producao,
    obter_engines,
)

DATABASE_ESPERADO = 'controle-interno'
TIPOS_PADRAO = (1, 2, 4, 7)          # ALUGUEL, SUBSTITUIÇÃO, RESERVA, AVULSO
MOVIMENTO_DEVOLUCAO = 3
STATUS_AGUARDANDO_CARREGAMENTO = 10
LOTE_PADRAO = 5000

FASES = {
    'local': 'CONFIRMO LOCAL-REFATORADO',
    'producao': 'CONFIRMO PRODUCAO',
}


# ---------------------------------------------------------------------------
# Conexão e identidade
# ---------------------------------------------------------------------------
def conectar(destino: str):
    if destino == 'producao':
        return obter_engine_producao()
    # Local: usa o perfil explícito LOCAL_DB_* quando configurado; senão cai no
    # mesmo engine da migração (DB_HOST/DB_PORT, padrão localhost:3307).
    if os.getenv('LOCAL_DB_HOST'):
        return obter_engine_local_refatorado()
    return obter_engines()[0]


def identidade(conn):
    database, host, port = conn.execute(
        text('SELECT DATABASE(), @@hostname, @@port')
    ).one()
    if database != DATABASE_ESPERADO:
        raise ValueError(
            f'Conexão aponta para {database!r}; esperado {DATABASE_ESPERADO!r}.'
        )
    return database, host, port


# ---------------------------------------------------------------------------
# Seleção (mesma regra do Equipment::booted)
# ---------------------------------------------------------------------------
def _filtro_tipos(incluir_devolucao: bool) -> str:
    """Expressão SQL de tipos aceitos, opcionalmente com devolução no status 10."""
    tipos = ', '.join(str(t) for t in TIPOS_PADRAO)
    if not incluir_devolucao:
        return f'mi.movement_type_id IN ({tipos})'
    return (
        f'(mi.movement_type_id IN ({tipos}) OR '
        f'(e.status_id = {STATUS_AGUARDANDO_CARREGAMENTO} '
        f'AND mi.movement_type_id = {MOVIMENTO_DEVOLUCAO}))'
    )


_ULTIMO_ITEM = """
    SELECT mi.equipment_id, mi.id AS movement_item_id, mi.movement_id
    FROM (
        SELECT mi.equipment_id, mi.id, mi.movement_id,
               ROW_NUMBER() OVER (
                   PARTITION BY mi.equipment_id
                   ORDER BY mi.created_at DESC, mi.id DESC
               ) AS rn
        FROM movement_items mi
        JOIN movements m ON m.id = mi.movement_id
        JOIN equipments e ON e.id = mi.equipment_id
        WHERE mi.equipment_id IS NOT NULL
          AND mi.deleted_at IS NULL
          AND m.deleted_at IS NULL
          AND {filtro_tipos}
    ) mi
    WHERE mi.rn = 1
"""


def selecionar_candidatos(conn, incluir_devolucao=False, status=None,
                          inicio=None, fim=None):
    """Último item elegível por equipamento, apenas para campo nulo."""
    condicoes = [
        'e.deleted_at IS NULL',
        'e.last_movement_item_customer_id IS NULL',
    ]
    params = {}
    if status is not None:
        condicoes.append('e.status_id = :status')
        params['status'] = status
    if inicio is not None:
        condicoes.append('e.id >= :inicio')
        params['inicio'] = inicio
    if fim is not None:
        condicoes.append('e.id <= :fim')
        params['fim'] = fim

    sql = f"""
        SELECT e.id AS equipment_id, e.number, e.status_id,
               ult.movement_item_id, ult.movement_id
        FROM equipments e
        JOIN ({_ULTIMO_ITEM.format(filtro_tipos=_filtro_tipos(incluir_devolucao))}) ult
          ON ult.equipment_id = e.id
        WHERE {' AND '.join(condicoes)}
        ORDER BY e.id
    """
    return [
        dict(linha._mapping)
        for linha in conn.execute(text(sql), params)
    ]


def contar_elegiveis(conn, incluir_devolucao=False, status=None):
    """Pré-checagem por status (não materializa candidatos)."""
    cond_status = 'AND e.status_id = :status' if status is not None else ''
    sql = f"""
        SELECT e.status_id, COUNT(*) AS elegiveis
        FROM equipments e
        WHERE e.deleted_at IS NULL
          AND e.last_movement_item_customer_id IS NULL
          {cond_status}
          AND EXISTS (
            SELECT 1
            FROM movement_items mi
            JOIN movements m ON m.id = mi.movement_id
            WHERE mi.equipment_id = e.id
              AND mi.deleted_at IS NULL
              AND m.deleted_at IS NULL
              AND {_filtro_tipos(incluir_devolucao)}
          )
        GROUP BY e.status_id
        ORDER BY e.status_id
    """
    params = {'status': status} if status is not None else {}
    return [
        (linha.status_id, linha.elegiveis)
        for linha in conn.execute(text(sql), params)
    ]


def contar_devolucao_apenas(conn):
    """Status 10 nulos cujo último item é DEVOLUÇÃO (não seriam preenchidos)."""
    sql = f"""
        SELECT COUNT(*)
        FROM equipments e
        WHERE e.deleted_at IS NULL
          AND e.last_movement_item_customer_id IS NULL
          AND e.status_id = {STATUS_AGUARDANDO_CARREGAMENTO}
          AND EXISTS (
            SELECT 1 FROM movement_items mi
            JOIN movements m ON m.id = mi.movement_id
            WHERE mi.equipment_id = e.id
              AND mi.deleted_at IS NULL AND m.deleted_at IS NULL
              AND mi.movement_type_id = {MOVIMENTO_DEVOLUCAO}
          )
          AND NOT EXISTS (
            SELECT 1 FROM movement_items mi
            JOIN movements m ON m.id = mi.movement_id
            WHERE mi.equipment_id = e.id
              AND mi.deleted_at IS NULL AND m.deleted_at IS NULL
              AND mi.movement_type_id IN ({', '.join(map(str, TIPOS_PADRAO))})
          )
    """
    return conn.execute(text(sql)).scalar()


# ---------------------------------------------------------------------------
# Aplicação
# ---------------------------------------------------------------------------
def aplicar_candidatos(conn, candidatos):
    """Grava por lotes, com guardas de nulidade e de vínculo item↔equipamento."""
    if not candidatos:
        return 0
    sql = text("""
        UPDATE equipments
        SET last_movement_item_customer_id = :movimento_item_id,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = :equipment_id
          AND deleted_at IS NULL
          AND last_movement_item_customer_id IS NULL
          AND EXISTS (
            SELECT 1 FROM movement_items mi
            WHERE mi.id = :movimento_item_id
              AND mi.equipment_id = :equipment_id
              AND mi.deleted_at IS NULL
          )
    """)
    resultado = conn.execute(sql, [
        {
            'movimento_item_id': c['movement_item_id'],
            'equipment_id': c['equipment_id'],
        }
        for c in candidatos
    ])
    return resultado.rowcount or 0


def pos_checagem(conn):
    restantes = conn.execute(text(f"""
        SELECT COUNT(*) FROM equipments e
        WHERE e.deleted_at IS NULL
          AND e.last_movement_item_customer_id IS NULL
          AND EXISTS (
            SELECT 1 FROM movement_items mi
            JOIN movements m ON m.id = mi.movement_id
            WHERE mi.equipment_id = e.id
              AND mi.deleted_at IS NULL AND m.deleted_at IS NULL
              AND mi.movement_type_id IN ({', '.join(map(str, TIPOS_PADRAO))})
          )
    """)).scalar()
    invalidos = conn.execute(text("""
        SELECT COUNT(*) FROM equipments e
        LEFT JOIN movement_items mi ON mi.id = e.last_movement_item_customer_id
        WHERE e.last_movement_item_customer_id IS NOT NULL
          AND (mi.id IS NULL OR mi.equipment_id <> e.id)
    """)).scalar()
    return restantes, invalidos


def _amostra(conn, equipamentos):
    if not equipamentos:
        return []
    sql = text("""
        SELECT e.number, e.last_movement_item_customer_id, mi.movement_id,
               m.recipient_customer_id
        FROM equipments e
        JOIN movement_items mi ON mi.id = e.last_movement_item_customer_id
        JOIN movements m ON m.id = mi.movement_id
        WHERE e.id IN :ids
        ORDER BY e.id
    """).bindparams(bindparam('ids', expanding=True))
    return [
        dict(linha._mapping)
        for linha in conn.execute(sql, {'ids': tuple(equipamentos)})
    ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse(argv):
    parser = argparse.ArgumentParser(
        description='Preenche equipments.last_movement_item_customer_id '
                    '(movement_items.id) sem sobrescrever valores existentes.')
    parser.add_argument('--destino', choices=('local', 'producao'),
                        default='local', help='banco alvo (padrão: local)')
    parser.add_argument('--apply', action='store_true',
                        help='grava as alterações (padrão: dry-run)')
    parser.add_argument('--confirmar', default='',
                        help='frase de confirmação: CONFIRMO LOCAL-REFATORADO '
                             'ou CONFIRMO PRODUCAO')
    parser.add_argument('--incluir-devolucao-status10', action='store_true',
                        help='considera DEVOLUÇÃO apenas para status 10')
    parser.add_argument('--lote', type=int, default=LOTE_PADRAO,
                        help=f'linhas por transação (padrão: {LOTE_PADRAO})')
    parser.add_argument('--limpar-orfaos', action='store_true',
                        help='zera last_movement_item_customer_id que aponta '
                             'para movement_items inexistente/trocado antes de '
                             'preencher (necessário após --replace)')
    parser.add_argument('--json', default='',
                        help='grava o relatório JSON no caminho informado')
    parser.add_argument('--somente-status', type=int, default=None,
                        help='restringe a um status_id específico')
    return parser.parse_args(argv)


def _chunk(lista, tamanho):
    for i in range(0, len(lista), tamanho):
        yield lista[i:i + tamanho]


def executar(args):
    engine = conectar(args.destino)
    relatorio = {'destino': args.destino, 'incluir_devolucao_status10':
                 args.incluir_devolucao_status10}
    try:
        with engine.connect() as conn:
            database, host, port = identidade(conn)
            print(f'Destino: {args.destino} | DATABASE()={database!r} '
                  f'| @@hostname={host!r} | @@port={port}')
            relatorio['identidade'] = {'database': database, 'host': host,
                                       'port': port}

            nulos = conn.execute(text(
                'SELECT COUNT(*) FROM equipments WHERE deleted_at IS NULL '
                'AND last_movement_item_customer_id IS NULL')).scalar()
            preenchidos = conn.execute(text(
                'SELECT COUNT(*) FROM equipments WHERE deleted_at IS NULL '
                'AND last_movement_item_customer_id IS NOT NULL')).scalar()
            print(f'\nEquipamentos: {preenchidos} preenchidos, {nulos} nulos.')

            elegiveis_padrao = contar_elegiveis(conn, status=args.somente_status)
            print('Elegíveis (tipos 1,2,4,7) por status:',
                  dict(elegiveis_padrao) or 'nenhum')
            devolucao_apenas = contar_devolucao_apenas(conn)
            print(f'Status 10 nulos com só devolução (não preenchidos sem flag): '
                  f'{devolucao_apenas}')
            relatorio['pre_checagem'] = {
                'nulos': nulos, 'preenchidos': preenchidos,
                'elegiveis_por_status': dict(elegiveis_padrao),
                'devolucao_apenas_status10': devolucao_apenas,
            }

            if not args.apply:
                candidatos = selecionar_candidatos(
                    conn, incluir_devolucao=args.incluir_devolucao_status10,
                    status=args.somente_status)
                print(f'\nDRY-RUN: {len(candidatos)} candidato(s) seriam atualizados.')
                for c in candidatos[:5]:
                    print('  ex.:', c)
                relatorio['dry_run'] = {'candidatos': len(candidatos)}
                _dump(relatorio, args.json)
                return 0

            if args.confirmar != FASES[args.destino]:
                raise ValueError(
                    f'Confirmação inválida para {args.destino}. '
                    f'Use --confirmar "{FASES[args.destino]}".')

        if args.limpar_orfaos:
            with engine.begin() as conn:
                limpos = conn.execute(text("""
                    UPDATE equipments e
                    LEFT JOIN movement_items mi
                           ON mi.id = e.last_movement_item_customer_id
                    SET e.last_movement_item_customer_id = NULL,
                        e.updated_at = CURRENT_TIMESTAMP
                    WHERE e.last_movement_item_customer_id IS NOT NULL
                      AND (mi.id IS NULL OR mi.equipment_id <> e.id)
                """)).rowcount or 0
            print(f'\n🧹 Órfãos limpos: {limpos} equipamento(s) com '
                  f'last_movement_item_customer_id inválido.')
            relatorio['orfaos_limpos'] = limpos

        total = 0
        aplicados = 0
        ids = []
        while True:
            with engine.begin() as conn:
                candidatos = selecionar_candidatos(
                    conn, incluir_devolucao=args.incluir_devolucao_status10,
                    status=args.somente_status)
                if not candidatos:
                    break
                lote = candidatos[:args.lote]
                n = aplicar_candidatos(conn, lote)
            total += len(lote)
            aplicados += n
            ids.extend(c['equipment_id'] for c in lote)
            print(f'  lote: {len(lote)} selecionados, {n} gravados '
                  f'(total {aplicados})')
            if n == 0:
                raise ValueError(
                    'Nenhuma linha gravada no lote; abortando para evitar loop.')
            if len(candidatos) <= args.lote:
                break

        with engine.connect() as conn:
            restantes, invalidos = pos_checagem(conn)
            print(f'\nAplicado: {aplicados} equipamento(s).')
            print(f'Pós-checagem: elegíveis restantes={restantes}, '
                  f'ids inválidos={invalidos}')
            relatorio['aplicacao'] = {
                'selecionados': total, 'gravados': aplicados,
                'restantes': restantes, 'invalidos': invalidos,
                'amostra': _amostra(conn, ids[:20]),
            }
            _dump(relatorio, args.json)
            if invalidos:
                raise ValueError('Integridade violada: há ids inválidos.')
            if restantes and not args.incluir_devolucao_status10:
                print('Aviso: restaram elegíveis; verifique novas cargas '
                      'ou use --incluir-devolucao-status10 para o caso de '
                      'devolução no status 10.')
        return 0
    finally:
        engine.dispose()


def _dump(relatorio, caminho):
    if not caminho:
        return
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2,
                                  default=str), encoding='utf-8')
    print(f'Relatório: {destino}')


def main(argv=None):
    args = _parse(argv)
    try:
        return executar(args)
    except (ValueError, EOFError) as erro:
        print(f'ERRO: {erro}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

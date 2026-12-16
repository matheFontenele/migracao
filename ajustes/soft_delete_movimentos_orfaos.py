#!/usr/bin/env python3
"""Soft delete dos movimentos órfãos do delta "Protocolo producao".

Dois movimentos redundantes (ids fixos ``34718`` nº 565684 e ``34740`` nº
562721) foram criados pelo delta duplicando lados de substituição que já
existem de forma canônica. Cada um carrega UM único ``movement_item``, com
``equipment_id IS NULL`` e ``product_item_id IS NULL`` (sem equipamento nem
produto): inertes, mas ruído. Aprovado soft delete.

Relacionamentos (resolvidos em runtime — os ids abaixo são só documentação):
- service_orders 34725 (de 34718) e 34747 (de 34740);
- movement_items 90703 (mov 34718) e 90734 (mov 34740);
- service_order_items das ordens acima (90669, 90693);
- shipment_movements/shipments 86157 (só 34718) e 86158 (só 34740);
- shipment_items 90667 (item 90703) e 90681 (item 90734);
- volume_items 82462 (volume 30929): SEM coluna ``deleted_at`` — PRESERVADO.

Regras de segurança:
- dry-run por padrão; gravar exige ``--apply`` e a frase de confirmação;
- exige ``SELECT DATABASE()`` == ``controle-interno``;
- faz backup (``soft_del_bkp_YYYYMMDD_<tabela>``) das linhas antes de gravar;
- soft delete só onde ``deleted_at IS NULL`` — idempotente;
- não toca ``volume_items``/``volumes``.

Uso:
    # dry-run local
    LOCAL_DB_HOST=127.0.0.1 LOCAL_DB_PORT=3307 LOCAL_DB_USER=root \\
        LOCAL_DB_PASS=root python ajustes/soft_delete_movimentos_orfaos.py \\
        --destino local

    # aplicar local
    python ajustes/soft_delete_movimentos_orfaos.py \\
        --destino local --apply --confirmar "CONFIRMO LOCAL-REFATORADO"

    # produção (PROD_DB_*)
    python ajustes/soft_delete_movimentos_orfaos.py \\
        --destino producao --apply --confirmar "CONFIRMO PRODUCAO"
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

from config.database import (  # noqa: E402
    obter_engine_local_refatorado,
    obter_engine_producao,
)

DATABASE_ESPERADO = 'controle-interno'
MOVIMENTOS_ALVO = (34718, 34740)          # nº 565684 e 562721
FASES = {
    'local': 'CONFIRMO LOCAL-REFATORADO',
    'producao': 'CONFIRMO PRODUCAO',
}

# Ordem de gravação. ``volume_items`` fica de fora (sem ``deleted_at``):
# preservado como inerte.
ORDEM_APAGAR = (
    ('equipment_history', 'movement_item_id'),
    ('shipment_items', 'id'),
    ('movement_items', 'id'),
    ('shipment_movements', 'id'),
    ('shipments', 'id'),
    ('service_order_items', 'id'),
    ('service_orders', 'id'),
    ('movements', 'id'),
)

# Tabelas que recebem backup (SELECT * das linhas a apagar).
TABELAS_BACKUP = (
    'movements', 'service_orders', 'service_order_items', 'movement_items',
    'shipment_movements', 'shipments', 'shipment_items',
)

# Coluna de vínculo usada no escopo de cada tabela.
COLUNA = {
    'movements': 'id', 'service_orders': 'id', 'service_order_items': 'id',
    'movement_items': 'id', 'shipment_movements': 'id', 'shipments': 'id',
    'shipment_items': 'id', 'equipment_history': 'movement_item_id',
    'volume_items': 'movement_item_id',
}


# ---------------------------------------------------------------------------
# Conexão e identidade
# ---------------------------------------------------------------------------
def conectar(destino: str):
    if destino == 'producao':
        return obter_engine_producao()
    return obter_engine_local_refatorado()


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
# Resolução dinâmica dos dependentes
# ---------------------------------------------------------------------------
def _sql(comando: str):
    return text(comando).bindparams(bindparam('ids', expanding=True))


def _ids(conn, comando: str, ids):
    if not ids:
        return []
    return [int(i) for i in conn.execute(
        _sql(comando), {'ids': tuple(ids)}).scalars()]


def resolver(conn) -> dict:
    """Todos os ids dependentes dos movimentos-alvo, por consulta."""
    movs = list(MOVIMENTOS_ALVO)
    so_ids = _ids(conn,
                  'SELECT service_order_id FROM movements '
                  'WHERE id IN :ids AND service_order_id IS NOT NULL', movs)
    mi_ids = _ids(conn,
                  'SELECT id FROM movement_items WHERE movement_id IN :ids', movs)
    soi_ids = _ids(conn,
                   'SELECT id FROM service_order_items '
                   'WHERE service_order_id IN :ids', so_ids)
    sm_ids = _ids(conn,
                  'SELECT id FROM shipment_movements WHERE movement_id IN :ids',
                  movs)
    sh_ids = _ids(conn,
                  'SELECT id FROM shipments WHERE id IN '
                  '(SELECT shipment_id FROM shipment_movements '
                  ' WHERE movement_id IN :ids)', movs)
    sit_ids = _ids(conn,
                   'SELECT id FROM shipment_items '
                   'WHERE movement_item_id IN :ids', mi_ids)
    vol_ids = _ids(conn,
                   'SELECT id FROM volume_items WHERE movement_item_id IN :ids',
                   mi_ids)
    return {
        'movements': movs,
        'service_orders': so_ids,
        'service_order_items': soi_ids,
        'movement_items': mi_ids,
        'shipment_movements': sm_ids,
        'shipments': sh_ids,
        'shipment_items': sit_ids,
        'volume_items': vol_ids,
    }


def escopo(recursos: dict) -> dict:
    """ids a apagar por tabela (inclui equipment_history via movement_item)."""
    por_tabela = dict(recursos)
    por_tabela['equipment_history'] = recursos['movement_items']
    return por_tabela


def _ativos(conn, tabela: str, coluna: str, ids) -> int:
    if not ids:
        return 0
    return int(conn.execute(
        _sql(f'SELECT COUNT(*) FROM {tabela} '
             f'WHERE {coluna} IN :ids AND deleted_at IS NULL'),
        {'ids': tuple(ids)}).scalar_one())


def _apagar(conn, tabela: str, coluna: str, ids) -> int:
    if not ids:
        return 0
    return int(conn.execute(
        _sql(f'UPDATE {tabela} SET deleted_at = NOW() '
             f'WHERE {coluna} IN :ids AND deleted_at IS NULL'),
        {'ids': tuple(ids)}).rowcount or 0)


# ---------------------------------------------------------------------------
# Backup e aplicação
# ---------------------------------------------------------------------------
def _backup(conn, tabela: str, coluna: str, ids, nome: str):
    existe = conn.execute(text(
        'SELECT COUNT(*) FROM information_schema.tables '
        'WHERE table_schema = DATABASE() AND table_name = :n'),
        {'n': nome}).scalar_one()
    if existe:
        n = conn.execute(text(f'SELECT COUNT(*) FROM {nome}')).scalar_one()
        return nome, int(n), False
    if not ids:
        return nome, 0, False
    conn.execute(
        _sql(f'CREATE TABLE {nome} AS SELECT * FROM {tabela} '
             f'WHERE {coluna} IN :ids AND deleted_at IS NULL'),
        {'ids': tuple(ids)})
    n = conn.execute(text(f'SELECT COUNT(*) FROM {nome}')).scalar_one()
    return nome, int(n), True


# ---------------------------------------------------------------------------
# Pós-checagem
# ---------------------------------------------------------------------------
def pos_checagem(conn, recursos: dict) -> list:
    falhas = []
    alvos_ativos = _ativos(conn, 'movements', 'id', MOVIMENTOS_ALVO)
    if alvos_ativos:
        falhas.append(f'{alvos_ativos} movimento(s)-alvo ainda ativo(s)')

    for tabela in ('service_orders', 'service_order_items', 'movement_items',
                   'shipment_movements', 'shipments', 'shipment_items'):
        n = _ativos(conn, tabela, COLUNA[tabela], recursos[tabela])
        if n:
            falhas.append(f'{n} {tabela} ativo(s) restante(s)')

    mi_ids = recursos['movement_items']
    if mi_ids:
        refs = int(conn.execute(
            _sql('SELECT COUNT(*) FROM equipments '
                 'WHERE last_movement_item_customer_id IN :ids'),
            {'ids': tuple(mi_ids)}).scalar_one())
        if refs:
            falhas.append(
                f'{refs} equipment(s) referenciam movement_items-alvo')
    return falhas


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse(argv):
    parser = argparse.ArgumentParser(description=(
        'Soft delete dos movimentos órfãos 34718/34740 e dependentes '
        '(dry-run por padrão).'))
    parser.add_argument('--destino', choices=('local', 'producao'),
                        default='local', help='banco alvo (padrão: local)')
    parser.add_argument('--apply', action='store_true',
                        help='grava os soft deletes (padrão: dry-run)')
    parser.add_argument('--confirmar', default='',
                        help='frase de confirmação: CONFIRMO LOCAL-REFATORADO '
                             'ou CONFIRMO PRODUCAO')
    parser.add_argument('--json', default='',
                        help='grava o relatório JSON no caminho informado')
    return parser.parse_args(argv)


def _dump(relatorio, caminho):
    if not caminho:
        return
    destino = Path(caminho)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2,
                                  default=str), encoding='utf-8')
    print(f'Relatório: {destino}')


def executar(args):
    engine = conectar(args.destino)
    relatorio = {'destino': args.destino,
                 'movimentos_alvo': list(MOVIMENTOS_ALVO)}
    try:
        with engine.connect() as conn:
            database, host, port = identidade(conn)
            print(f'Destino: {args.destino} | DATABASE()={database!r} '
                  f'| @@hostname={host!r} | @@port={port}')
            relatorio['identidade'] = {'database': database, 'host': host,
                                       'port': port}

            recursos = resolver(conn)
            por_tabela = escopo(recursos)

            print('\nMovimentos-alvo:', list(MOVIMENTOS_ALVO))
            print('Ids resolvidos:')
            for tabela in ('service_orders', 'movement_items',
                           'service_order_items', 'shipment_movements',
                           'shipments', 'shipment_items', 'volume_items',
                           'equipment_history'):
                ids = por_tabela.get(tabela, recursos.get(tabela, []))
                print(f'  {tabela}: {ids}')

            plano = {}
            print('\nPlano (ativos a soft-deletar):')
            for tabela in TABELAS_BACKUP:
                ids = por_tabela[tabela]
                n = _ativos(conn, tabela, COLUNA[tabela], ids)
                plano[tabela] = {'ids': ids, 'ativos': n}
                print(f'  {tabela}: {n} linha(s) ativa(s)  ids={ids}')
            eh = _ativos(conn, 'equipment_history', 'movement_item_id',
                         por_tabela['equipment_history'])
            plano['equipment_history'] = {
                'ids': por_tabela['equipment_history'], 'ativos': eh}
            print(f'  equipment_history: {eh} linha(s) ativa(s)')
            print(f'  volume_items: {len(recursos["volume_items"])} linha(s) '
                  f'— PRESERVADO (sem deleted_at, inerte)')
            relatorio['plano'] = plano

            if not args.apply:
                print('\nDRY-RUN: nada foi gravado. Use --apply para aplicar.')
                _dump(relatorio, args.json)
                return 0

            if args.confirmar != FASES[args.destino]:
                raise ValueError(
                    f'Confirmação inválida para {args.destino}. '
                    f'Use --confirmar "{FASES[args.destino]}".')

        marca = datetime.now().strftime('%Y%m%d')
        backups = {}
        apagados = {}
        with engine.begin() as conn:
            for tabela in TABELAS_BACKUP:
                nome = f'soft_del_bkp_{marca}_{tabela}'
                nome, n, criado = _backup(conn, tabela, COLUNA[tabela],
                                          por_tabela[tabela], nome)
                backups[tabela] = {'tabela': nome, 'linhas': n,
                                   'criado_agora': criado}
            for tabela, coluna in ORDEM_APAGAR:
                apagados[tabela] = _apagar(conn, tabela, coluna,
                                           por_tabela.get(tabela, []))

        with engine.connect() as conn:
            falhas = pos_checagem(conn, recursos)

        relatorio['backups'] = backups
        relatorio['apagados'] = apagados

        print('\nBackups:')
        for tabela, info in backups.items():
            estado = 'criado' if info['criado_agora'] else 'já existia'
            print(f'  {info["tabela"]}: {info["linhas"]} linha(s) ({estado})')

        print('\nSoft deletes aplicados:')
        for tabela, _ in ORDEM_APAGAR:
            print(f'  {tabela}: {apagados[tabela]} linha(s)')

        print('\nPós-checagem:')
        if falhas:
            for f in falhas:
                print(f'  ✗ {f}')
        else:
            print('  ✓ movimentos-alvo e dependentes sem linhas ativas')
            print('  ✓ nenhum equipment referencia os movement_items-alvo')
        print(f'  ⓘ volume_items {recursos["volume_items"]} e volumes '
              f'permanecem: sem coluna deleted_at, inertes (não tocados).')

        _dump(relatorio, args.json)

        if falhas:
            raise ValueError('Pós-checagem falhou: ' + '; '.join(falhas))
        return 0
    finally:
        engine.dispose()


def main(argv=None):
    args = _parse(argv)
    try:
        return executar(args)
    except (ValueError, EOFError) as erro:
        print(f'ERRO: {erro}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

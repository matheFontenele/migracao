"""Backfill de ``service_order_items.exchange_approval_status``.

Espelha a migração do Laravel
``2026_10_07_000001_add_exchange_approval_to_service_order_items.php``:

- ``is_exchange = 1`` **com** ``movement_items``  -> ``approved``
  (o item já foi atendido; a aprovação é retroativa);
- ``is_exchange = 1`` **sem** ``movement_items`` -> ``pending``
  (aguarda decisão de Gestor/Admin antes de ser atendido).

Por que é necessário: a migração grava ``service_order_items`` em SQL puro e não
passa pelo hook do model ``ServiceOrderItem`` (que seta ``pending`` ao salvar).
Sem este backfill os itens ficam com ``exchange_approval_status IS NULL``, e o
app então:

- bloqueia a expedição — ``MovementItemService`` exige ``approved``
  ("Este excedente ainda aguarda aprovação e não pode ser atendido");
- não mostra o item na fila de aprovação — ``ServiceOrderService`` filtra
  ``exchange_approval_status = 'pending'``.

Regras de segurança:
- só preenche quando ``exchange_approval_status IS NULL`` (nunca sobrescreve
  decisão já tomada, nem ``rejected``);
- nada além dessa coluna é alterado;
- idempotente;
- dry-run por padrão; gravar exige ``--apply`` e a frase de confirmação.

Uso:
    # dry-run local
    python ajustes_pos_migracao/backfill_exchange_approval.py

    # aplicar local
    python ajustes_pos_migracao/backfill_exchange_approval.py \\
        --destino local --apply --confirmar "CONFIRMO LOCAL-REFATORADO"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ajustes_pos_migracao.backfill_last_movement_item import (  # noqa: E402
    FASES,
    conectar,
    identidade,
)

APROVADO = 'approved'
PENDENTE = 'pending'

# Espelha o `whereExists`/`whereNotExists` do Laravel: só a existência do
# movement_item conta, inclusive os deletados (o app não filtra deleted_at).
# ``{alvo}`` é a coluna que identifica o item dentro do UPDATE.
_TEM_MOVIMENTO = """
    EXISTS (SELECT 1 FROM movement_items mi
             WHERE mi.service_order_item_id = {alvo})
"""


def contar(conn) -> dict:
    linha = conn.execute(text(f"""
        SELECT
            SUM(soi.is_exchange = 1 AND {_TEM_MOVIMENTO.format(alvo='soi.id')}
                AND soi.exchange_approval_status IS NULL) AS aprovar,
            SUM(soi.is_exchange = 1 AND NOT {_TEM_MOVIMENTO.format(alvo='soi.id')}
                AND soi.exchange_approval_status IS NULL) AS pendentes,
            SUM(soi.is_exchange = 1 AND soi.exchange_approval_status IS NOT NULL)
                AS ja_decididos,
            SUM(soi.is_exchange = 1) AS total
        FROM service_order_items soi
    """)).one()
    return {
        'aprovar': int(linha[0] or 0),
        'pendentes': int(linha[1] or 0),
        'ja_decididos': int(linha[2] or 0),
        'total_is_exchange': int(linha[3] or 0),
    }


def aplicar(conn) -> dict:
    aprovados = conn.execute(text(f"""
        UPDATE service_order_items
           SET exchange_approval_status = '{APROVADO}'
         WHERE is_exchange = 1
           AND exchange_approval_status IS NULL
           AND {_TEM_MOVIMENTO.format(alvo='service_order_items.id')}
    """)).rowcount or 0
    pendentes = conn.execute(text(f"""
        UPDATE service_order_items
           SET exchange_approval_status = '{PENDENTE}'
         WHERE is_exchange = 1
           AND exchange_approval_status IS NULL
           AND NOT {_TEM_MOVIMENTO.format(alvo='service_order_items.id')}
    """)).rowcount or 0
    return {'aprovados': aprovados, 'pendentes': pendentes}


def pos_checagem(conn) -> dict:
    nulos = conn.execute(text(
        'SELECT COUNT(*) FROM service_order_items '
        'WHERE is_exchange = 1 AND exchange_approval_status IS NULL'
    )).scalar()
    invalidos = conn.execute(text(
        "SELECT COUNT(*) FROM service_order_items "
        "WHERE exchange_approval_status IS NOT NULL "
        "AND exchange_approval_status NOT IN ('pending', 'approved', 'rejected')"
    )).scalar()
    return {'nulos': int(nulos or 0), 'invalidos': int(invalidos or 0)}


def _dump(relatorio: dict, destino: str) -> None:
    if not destino:
        return
    caminho = Path(destino)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2),
                       encoding='utf-8')
    print(f'\n📄 Relatório: {caminho}')


def _parse(argv):
    parser = argparse.ArgumentParser(
        description='Preenche service_order_items.exchange_approval_status '
                    'segundo a regra do app (approved com movimento, '
                    'pending sem movimento).')
    parser.add_argument('--destino', choices=('local', 'producao'),
                        default='local', help='banco alvo (padrão: local)')
    parser.add_argument('--apply', action='store_true',
                        help='grava as alterações (padrão: dry-run)')
    parser.add_argument('--confirmar', default='',
                        help='frase de confirmação: CONFIRMO LOCAL-REFATORADO '
                             'ou CONFIRMO PRODUCAO')
    parser.add_argument('--json', default='',
                        help='grava o relatório JSON no caminho informado')
    return parser.parse_args(argv)


def executar(args) -> int:
    engine = conectar(args.destino)
    relatorio = {'destino': args.destino}
    with engine.connect() as conn:
        database, host, port = identidade(conn)
        print(f'Destino: {args.destino} | DATABASE()={database!r} '
              f'| @@hostname={host!r} | @@port={port}')
        relatorio['identidade'] = {'database': database, 'host': host,
                                   'port': port}
        antes = contar(conn)
        print(f"\nItens is_exchange=1: {antes['total_is_exchange']:,}"
              f" | já decididos: {antes['ja_decididos']:,}")
        print(f"  -> approved (já atendidos): {antes['aprovar']:,}")
        print(f"  -> pending  (sem movimento): {antes['pendentes']:,}")
        relatorio['antes'] = antes

    if not args.apply:
        print('\nDRY-RUN: nada foi gravado. Use --apply para gravar.')
        _dump(relatorio, args.json)
        return 0

    if args.confirmar != FASES[args.destino]:
        raise ValueError(
            f'Confirmação inválida para {args.destino}. '
            f'Use --confirmar "{FASES[args.destino]}".')

    with engine.begin() as conn:
        resultado = aplicar(conn)
    print(f"\n✅ Aplicado: {resultado['aprovados']:,} approved | "
          f"{resultado['pendentes']:,} pending")
    relatorio['aplicado'] = resultado

    with engine.connect() as conn:
        depois = pos_checagem(conn)
    print(f"Pós-checagem: nulos restantes={depois['nulos']:,}, "
          f"status inválidos={depois['invalidos']:,}")
    relatorio['depois'] = depois
    _dump(relatorio, args.json)
    if depois['nulos'] or depois['invalidos']:
        return 1
    return 0


def main(argv=None) -> int:
    return executar(_parse(argv))


if __name__ == '__main__':
    raise SystemExit(main())

"""Reconstrói ``contract_recipient_addresses`` a partir dos destinatários.

A tabela é **derivada**: cada contrato recebe os endereços dos customers
vinculados em ``contract_recipient_customers``. Nenhum passo do repositório a
populava, e o ``reset_banco`` recria ``contracts``/``addresses`` com ids a
partir de 1 sem limpá-la. As linhas antigas passavam a apontar para outros
contratos/endereços (ids reciclados), inclusive entre organizações.

Regra aplicada:

    contract_recipient_addresses(contract_id, address_id) =
      DISTINCT pares de contract_recipient_customers.contract_id
      com os endereços do customer vinculado
      (addresses.addressable_type = 'customer', address e customer não
      deletados).

A unique key (contract_id, address_id) é respeitada por construção (DISTINCT).

Uso:
    # dry-run (mostra o estado atual e quantos pares seriam gravados)
    python ajustes_pos_migracao/rebuild_recipient_addresses.py

    # aplicar
    python ajustes_pos_migracao/rebuild_recipient_addresses.py \\
        --apply --confirmar "CONFIRMO LOCAL-REFATORADO"
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.database import obter_engines  # noqa: E402

DATABASE_ESPERADO = 'controle-interno'
FRASE_CONFIRMACAO = 'CONFIRMO LOCAL-REFATORADO'

SQL_ESTADO = text("""
    SELECT
      COUNT(*) AS total,
      SUM(a.id IS NULL) AS endereco_inexistente,
      SUM(a.id IS NOT NULL AND EXISTS (
          SELECT 1 FROM contract_recipient_customers crc
          WHERE crc.contract_id = cra.contract_id
            AND crc.customer_id = a.addressable_id
      )) AS coerente,
      SUM(a.id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM contract_recipient_customers crc
          WHERE crc.contract_id = cra.contract_id
            AND crc.customer_id = a.addressable_id
      )) AS incoerente
    FROM contract_recipient_addresses cra
    LEFT JOIN addresses a ON a.id = cra.address_id
""")

SQL_PARES = text("""
    SELECT COUNT(*) AS pares, COUNT(DISTINCT contract_id) AS contratos
    FROM (
        SELECT DISTINCT crc.contract_id, a.id AS address_id
        FROM contract_recipient_customers crc
        JOIN customers cu ON cu.id = crc.customer_id AND cu.deleted_at IS NULL
        JOIN addresses a
          ON a.addressable_type = 'customer'
         AND a.addressable_id = crc.customer_id
         AND a.deleted_at IS NULL
    ) p
""")

SQL_INSERT = text("""
    INSERT INTO contract_recipient_addresses (contract_id, address_id, created_at, updated_at)
    SELECT DISTINCT crc.contract_id, a.id, NOW(), NOW()
    FROM contract_recipient_customers crc
    JOIN customers cu ON cu.id = crc.customer_id AND cu.deleted_at IS NULL
    JOIN addresses a
      ON a.addressable_type = 'customer'
     AND a.addressable_id = crc.customer_id
     AND a.deleted_at IS NULL
""")


def conectar():
    engine = obter_engines()[0]
    with engine.connect() as conn:
        if conn.execute(text('SELECT DATABASE()')).scalar() != DATABASE_ESPERADO:
            raise SystemExit(f'Banco inesperado (esperado {DATABASE_ESPERADO}).')
    return engine


def estado(conn):
    return conn.execute(SQL_ESTADO).mappings().one()


def pares(conn):
    return conn.execute(SQL_PARES).mappings().one()


def aplicar(conn):
    """Limpa e reconstrói na mesma transação; retorna linhas inseridas."""
    conn.execute(text('DELETE FROM contract_recipient_addresses'))
    resultado = conn.execute(SQL_INSERT)
    return resultado.rowcount


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Reconstrói contract_recipient_addresses a partir de '
                    'contract_recipient_customers x addresses.')
    parser.add_argument('--apply', action='store_true',
                        help='grava no banco (padrão: dry-run).')
    parser.add_argument('--confirmar', default='',
                        help=f'frase obrigatória para gravar: "{FRASE_CONFIRMACAO}".')
    args = parser.parse_args(argv)

    if args.apply and args.confirmar != FRASE_CONFIRMACAO:
        raise SystemExit(
            f'Para gravar use --apply --confirmar "{FRASE_CONFIRMACAO}".')

    engine = conectar()
    with engine.connect() as conn:
        antes = estado(conn)
        plano = pares(conn)

    print('📊 ESTADO ATUAL DE contract_recipient_addresses')
    print(f'   linhas              {antes["total"]}')
    print(f'   coerentes           {antes["coerente"]}')
    print(f'   incoerentes         {antes["incoerente"]}')
    print(f'   endereço inexistente {antes["endereco_inexistente"]}')
    print(f'   rebuild geraria     {plano["pares"]} pares '
          f'em {plano["contratos"]} contratos')

    if not args.apply:
        print('\n🔎 DRY-RUN: nada foi gravado.')
        return 0

    with engine.begin() as conn:
        inseridos = aplicar(conn)
    with engine.connect() as conn:
        depois = estado(conn)

    print(f'\n✅ REBUILD APLICADO: {inseridos} linhas inseridas.')
    print(f'   total agora         {depois["total"]}')
    print(f'   incoerentes         {depois["incoerente"]}')
    print(f'   endereço inexistente {depois["endereco_inexistente"]}')
    if depois['incoerente'] != 0 or depois['endereco_inexistente'] != 0:
        raise SystemExit('❌ Rebuild não zerou incoerências; verifique.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Testes do backfill de service_order_items.exchange_approval_status."""
import unittest

import sqlalchemy as sa

from ajustes_pos_migracao import backfill_exchange_approval as bf

DDL = [
    """CREATE TABLE service_order_items (
        id INTEGER PRIMARY KEY, is_exchange INTEGER NOT NULL DEFAULT 0,
        exchange_approval_status TEXT NULL)""",
    """CREATE TABLE movement_items (
        id INTEGER PRIMARY KEY, service_order_item_id INTEGER NULL,
        deleted_at TIMESTAMP NULL)""",
]


class BackfillExchangeApprovalTest(unittest.TestCase):

    def setUp(self):
        self.engine = sa.create_engine('sqlite://')
        with self.engine.begin() as c:
            for ddl in DDL:
                c.execute(sa.text(ddl))
            c.execute(sa.text("""
                INSERT INTO service_order_items (id, is_exchange, exchange_approval_status)
                VALUES (1, 1, NULL),   -- atendido -> approved
                       (2, 1, NULL),   -- sem movimento -> pending
                       (3, 1, 'rejected'),  -- decisão já tomada, não mexe
                       (4, 0, NULL),   -- não é exchange, não mexe
                       (5, 1, NULL),   -- atendido por item deletado -> approved
                       (6, 0, 'pending')  -- fora do escopo
            """))
            c.execute(sa.text("""
                INSERT INTO movement_items (id, service_order_item_id, deleted_at)
                VALUES (10, 1, NULL), (11, 5, '2024-01-01')
            """))

    def tearDown(self):
        self.engine.dispose()

    def _status(self, conn, item_id):
        return conn.execute(sa.text(
            "SELECT exchange_approval_status FROM service_order_items WHERE id = :i"),
            {'i': item_id}).scalar()

    def test_contagem_do_dry_run(self):
        with self.engine.connect() as conn:
            contagem = bf.contar(conn)
        self.assertEqual(contagem['total_is_exchange'], 4)
        self.assertEqual(contagem['aprovar'], 2)
        self.assertEqual(contagem['pendentes'], 1)
        self.assertEqual(contagem['ja_decididos'], 1)

    def test_aplicar_segue_a_regra_do_app(self):
        with self.engine.begin() as conn:
            resultado = bf.aplicar(conn)
        self.assertEqual(resultado, {'aprovados': 2, 'pendentes': 1})
        with self.engine.connect() as conn:
            self.assertEqual(self._status(conn, 1), 'approved')
            self.assertEqual(self._status(conn, 2), 'pending')
            self.assertEqual(self._status(conn, 5), 'approved')
            self.assertEqual(self._status(conn, 3), 'rejected')
            self.assertIsNone(self._status(conn, 4))
            self.assertEqual(self._status(conn, 6), 'pending')
            self.assertEqual(bf.pos_checagem(conn), {'nulos': 0, 'invalidos': 0})

    def test_idempotente(self):
        with self.engine.begin() as conn:
            bf.aplicar(conn)
        with self.engine.begin() as conn:
            self.assertEqual(bf.aplicar(conn), {'aprovados': 0, 'pendentes': 0})


if __name__ == '__main__':
    unittest.main()

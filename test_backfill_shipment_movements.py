"""Testes do backfill de shipment_movements (par envio x movimento)."""
import tempfile
import unittest
from pathlib import Path

import sqlalchemy as sa

import backfill_shipment_movements as bf

DDL = [
    """CREATE TABLE shipments (
        id INTEGER PRIMARY KEY, status_id INTEGER NOT NULL,
        created_at TIMESTAMP NULL, deleted_at TIMESTAMP NULL)""",
    """CREATE TABLE shipment_items (
        id INTEGER PRIMARY KEY, shipment_id INTEGER NOT NULL,
        movement_item_id INTEGER NULL, deleted_at TIMESTAMP NULL)""",
    """CREATE TABLE movement_items (
        id INTEGER PRIMARY KEY, movement_id INTEGER NOT NULL,
        deleted_at TIMESTAMP NULL)""",
    """CREATE TABLE movements (
        id INTEGER PRIMARY KEY, number TEXT NULL,
        recipient_customer_id INTEGER NULL, deleted_at TIMESTAMP NULL)""",
    """CREATE TABLE shipment_movements (
        id INTEGER PRIMARY KEY, shipment_id INTEGER NOT NULL,
        movement_id INTEGER NOT NULL, created_at TIMESTAMP NULL,
        updated_at TIMESTAMP NULL, deleted_at TIMESTAMP NULL)""",
]


class BackfillShipmentMovementsTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.audit = Path(self.dir.name) / "audit.csv"
        self.engine = sa.create_engine("sqlite://")
        with self.engine.begin() as c:
            for ddl in DDL:
                c.execute(sa.text(ddl))
            c.execute(sa.text("""
                INSERT INTO shipments (id, status_id, created_at, deleted_at)
                VALUES (1, 1, '2026-11-04 10:00:00', NULL),
                       (2, 1, '2026-11-04 10:00:00', NULL),
                       (3, 1, '2026-11-05 10:00:00', NULL),
                       (4, 1, '2026-11-06 10:00:00', '2026-11-07 10:00:00')"""))
            c.execute(sa.text("""
                INSERT INTO movement_items (id, movement_id, deleted_at)
                VALUES (10, 100, NULL), (11, 100, NULL), (12, 200, NULL),
                       (13, 300, NULL), (14, 300, '2026-11-05 10:00:00')"""))
            # envio 1: um movimento (2 itens); envio 2: dois movimentos;
            # envio 3: ja tem vinculo; envio 4: deletado.
            c.execute(sa.text("""
                INSERT INTO shipment_items (id, shipment_id, movement_item_id, deleted_at)
                VALUES (1, 1, 10, NULL), (2, 1, 11, NULL),
                       (3, 2, 12, NULL), (4, 2, 13, NULL),
                       (5, 2, 14, NULL),
                       (6, 3, 13, NULL), (7, 4, 12, NULL)"""))
            c.execute(sa.text("""
                INSERT INTO shipment_movements (id, shipment_id, movement_id,
                                                created_at, updated_at, deleted_at)
                VALUES (1, 3, 300, '2026-11-05 10:00:00', NULL, NULL)"""))

    def tearDown(self):
        self.engine.dispose()

    def _pares(self):
        pares, deletados = bf.carregar_pares(self.engine)
        return {(int(r.shipment_id), int(r.movement_id)) for r in pares.itertuples()}, deletados

    def test_deriva_par_dos_itens_do_envio(self):
        pares, _ = self._pares()
        self.assertEqual(pares, {(1, 100), (2, 200), (2, 300)})

    def test_ignora_vinculo_existente_item_deletado_e_envio_deletado(self):
        pares, _ = self._pares()
        self.assertNotIn((3, 300), pares)   # ja vinculado
        self.assertNotIn((2, 3000), pares)
        self.assertFalse(any(sid == 4 for sid, _ in pares))
        # item 14 esta deletado: nao gera par, mas 13 (vivo) gera (2, 300)
        self.assertIn((2, 300), pares)

    def test_preserva_vinculo_com_deleted_at(self):
        with self.engine.begin() as c:
            c.execute(sa.text("UPDATE shipment_movements SET deleted_at='2026-11-08' WHERE id=1"))
        pares, deletados = self._pares()
        self.assertEqual(deletados, 1)
        self.assertNotIn((3, 300), pares)

    def test_apply_insere_apenas_pares_ausentes_e_e_idempotente(self):
        antes = bf.contar_envios_sem_vinculo(self.engine)
        self.assertEqual(antes, 2)  # envios 1 e 2
        pares = bf.executar(self.engine, apply=True, audit_csv=str(self.audit))
        self.assertEqual(len(pares), 3)
        self.assertEqual(bf.contar_envios_sem_vinculo(self.engine), 0)
        with self.engine.connect() as c:
            total = c.execute(sa.text("SELECT COUNT(*) FROM shipment_movements")).scalar()
        self.assertEqual(total, 4)  # 1 existente + 3 novos
        # segunda passada nao insere nada
        restantes, _ = bf.carregar_pares(self.engine)
        self.assertEqual(len(restantes), 0)
        self.assertTrue(self.audit.exists())


if __name__ == "__main__":
    unittest.main()

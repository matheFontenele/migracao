"""Testes da extracao de vinculos envio x movimento do delta."""
import unittest
from datetime import datetime

import sqlalchemy as sa

from extrair_delta_prod import shipment_movements_of


class ShipmentMovementsTests(unittest.TestCase):

    def setUp(self):
        self.engine = sa.create_engine('sqlite://')
        with self.engine.begin() as c:
            c.execute(sa.text("""
                CREATE TABLE shipment_movements (
                    id INTEGER PRIMARY KEY, shipment_id INTEGER NOT NULL,
                    movement_id INTEGER NOT NULL, created_at TIMESTAMP NULL,
                    updated_at TIMESTAMP NULL, deleted_at TIMESTAMP NULL)"""))
            c.execute(sa.text("""
                INSERT INTO shipment_movements (id, shipment_id, movement_id, created_at)
                VALUES (1, 100, 10, '2026-11-05 09:00:00'),
                       (2, 100, 11, NULL),
                       (3, 200, 12, '2026-11-06 10:00:00'),
                       (4, 300, 13, '2026-10-01 08:00:00')"""))

    def tearDown(self):
        self.engine.dispose()

    def test_traz_vinculo_da_janela_e_dos_envios(self):
        with self.engine.connect() as c:
            rows = shipment_movements_of(
                c, datetime(2026, 11, 4), datetime(2026, 11, 13), {100})
        # 1 = janela + envio, 2 = envio com created_at nulo, 3 = janela
        self.assertEqual(sorted(r['id'] for r in rows), [1, 2, 3])

    def test_nao_duplica_quando_aparece_nas_duas_buscas(self):
        with self.engine.connect() as c:
            rows = shipment_movements_of(
                c, datetime(2026, 11, 4), datetime(2026, 11, 13), {100, 200})
        self.assertEqual(sorted(r['id'] for r in rows), [1, 2, 3])
        self.assertEqual(len(rows), len({r['id'] for r in rows}))

    def test_sem_envios_da_janela_mantem_so_a_janela(self):
        with self.engine.connect() as c:
            rows = shipment_movements_of(
                c, datetime(2026, 11, 4), datetime(2026, 11, 13), set())
        self.assertEqual([r['id'] for r in rows], [1, 3])


if __name__ == '__main__':
    unittest.main()

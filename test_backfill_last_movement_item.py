"""Testes do backfill de equipments.last_movement_item_customer_id."""
import unittest

import sqlalchemy as sa

from ajustes_pos_migracao import backfill_last_movement_item as bf

DDL = [
    """CREATE TABLE equipments (
        id INTEGER PRIMARY KEY, number TEXT, status_id INTEGER NOT NULL,
        address_id INTEGER NULL, quantity INTEGER NULL,
        last_movement_item_customer_id INTEGER NULL,
        deleted_at TIMESTAMP NULL, updated_at TIMESTAMP NULL)""",
    """CREATE TABLE movements (
        id INTEGER PRIMARY KEY, movement_type_id INTEGER NOT NULL,
        recipient_customer_id INTEGER NULL, created_at TIMESTAMP NULL,
        deleted_at TIMESTAMP NULL)""",
    """CREATE TABLE movement_items (
        id INTEGER PRIMARY KEY, equipment_id INTEGER NULL,
        movement_id INTEGER NOT NULL, movement_type_id INTEGER NOT NULL,
        created_at TIMESTAMP NULL, deleted_at TIMESTAMP NULL)""",
]


class BackfillTest(unittest.TestCase):

    def setUp(self):
        self.engine = sa.create_engine('sqlite://')
        with self.engine.begin() as c:
            for ddl in DDL:
                c.execute(sa.text(ddl))
            # movimentos (1 padrão, 3 devolução, 5 deletado)
            c.execute(sa.text("""
                INSERT INTO movements (id, movement_type_id, recipient_customer_id, created_at, deleted_at)
                VALUES (1,1,48,'2024-01-01',NULL),(2,2,48,'2024-02-01',NULL),
                       (3,3,95,'2024-03-01',NULL),(5,1,48,'2024-01-01','2024-06-01'),
                       (7,3,95,'2024-05-01',NULL)
            """))
            # equipamentos
            c.execute(sa.text("""
                INSERT INTO equipments (id, number, status_id, last_movement_item_customer_id, deleted_at)
                VALUES (1,'T1',2,NULL,NULL),(2,'T2',10,NULL,NULL),
                       (3,'T3',2,99,NULL),(4,'T4',2,NULL,NULL),
                       (5,'T5',2,NULL,NULL),(6,'T6',8,NULL,NULL),
                       (7,'T7',10,NULL,NULL)
            """))
            # itens: e1 tem aluguel antigo e substituição nova; e6 tem devolução
            # mais nova mas status 8 (não entra); e2 só devolução no status 10.
            c.execute(sa.text("""
                INSERT INTO movement_items (id, equipment_id, movement_id, movement_type_id, created_at, deleted_at)
                VALUES (10,1,1,1,'2024-01-01',NULL),(11,1,2,2,'2024-02-01',NULL),
                       (20,2,3,3,'2024-03-01',NULL),
                       (30,3,1,1,'2024-01-01',NULL),
                       (40,4,1,1,'2024-01-01','2024-06-01'),
                       (50,5,5,1,'2024-01-01',NULL),
                       (60,6,1,1,'2024-01-01',NULL),(61,6,7,3,'2024-05-01',NULL),
                       (70,7,1,1,'2024-01-01',NULL),(71,7,7,3,'2024-05-01',NULL)
            """))

    def tearDown(self):
        self.engine.dispose()

    def _ids(self, incluir_devolucao=False):
        with self.engine.connect() as c:
            cands = bf.selecionar_candidatos(c, incluir_devolucao=incluir_devolucao)
        return {x['equipment_id']: x['movement_item_id'] for x in cands}

    def test_escolhe_ultimo_item_dos_tipos_padrao(self):
        self.assertEqual(self._ids(), {1: 11, 6: 60, 7: 70})

    def test_nao_preenche_ja_preenchido_nem_invalido(self):
        ids = self._ids()
        self.assertNotIn(3, ids)  # já preenchido
        self.assertNotIn(4, ids)  # item deletado
        self.assertNotIn(5, ids)  # movimento deletado

    def test_devolucao_so_entra_no_status_10_com_flag(self):
        self.assertNotIn(2, self._ids(incluir_devolucao=False))
        com_flag = self._ids(incluir_devolucao=True)
        self.assertEqual(com_flag[2], 20)
        # status 8 continua usando só o tipo padrão
        self.assertEqual(com_flag[6], 60)
        # status 10 com devolução mais nova passa a usá-la
        self.assertEqual(com_flag[7], 71)

    def test_pre_checagem_conta_por_status(self):
        with self.engine.connect() as c:
            self.assertEqual(
                dict(bf.contar_elegiveis(c)), {2: 1, 8: 1, 10: 1}
            )
            self.assertEqual(bf.contar_devolucao_apenas(c), 1)

    def test_aplicacao_e_idempotente(self):
        with self.engine.begin() as c:
            cands = bf.selecionar_candidatos(c)
            n = bf.aplicar_candidatos(c, cands)
        self.assertEqual(n, 3)
        with self.engine.connect() as c:
            valores = dict(c.execute(sa.text(
                'SELECT id, last_movement_item_customer_id FROM equipments'
            )).all())
            self.assertEqual(valores[1], 11)
            self.assertEqual(valores[6], 60)
            self.assertEqual(valores[7], 70)
            self.assertIsNone(valores[2])
            # status/quantidade/endereço intactos
            linha = c.execute(sa.text(
                'SELECT status_id, quantity, address_id FROM equipments WHERE id=1'
            )).one()
            self.assertEqual(tuple(linha), (2, None, None))
        # segunda execução não encontra candidatos
        with self.engine.begin() as c:
            self.assertEqual(bf.selecionar_candidatos(c), [])
            self.assertEqual(bf.aplicar_candidatos(c, []), 0)

    def test_pos_checagem_detecta_id_invalido(self):
        with self.engine.begin() as c:
            c.execute(sa.text(
                'UPDATE equipments SET last_movement_item_customer_id=777 WHERE id=3'
            ))
        with self.engine.connect() as c:
            restantes, invalidos = bf.pos_checagem(c)
        self.assertEqual(restantes, 3)
        self.assertEqual(invalidos, 1)


if __name__ == '__main__':
    unittest.main()

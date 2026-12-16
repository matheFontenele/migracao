import unittest

import pandas as pd
from sqlalchemy import create_engine, text

from movimentos.migracao_manutencao import MigracaoManutencao


DDL = [
    """
    CREATE TABLE types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT, is_kit INTEGER,
        created_at TEXT, updated_at TEXT
    )
    """,
    """
    CREATE TABLE products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT, type_id INTEGER, is_asset INTEGER,
        length INTEGER, width INTEGER, height INTEGER, weight INTEGER,
        min_quantity INTEGER, max_quantity INTEGER,
        created_at TEXT, updated_at TEXT
    )
    """,
    """
    CREATE TABLE product_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT, product_id INTEGER, category_id INTEGER, condition_id INTEGER,
        address_id INTEGER, location_id INTEGER, organization_id INTEGER,
        average_cost INTEGER, quantity INTEGER,
        created_at TEXT, updated_at TEXT
    )
    """,
]


def _nova_engine():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        for ddl in DDL:
            conn.execute(text(ddl))
    return engine


def _objeto(engine):
    obj = MigracaoManutencao.__new__(MigracaoManutencao)
    obj.engine_new = engine
    return obj


def _df(tipo="MOUSE"):
    return pd.DataFrame(
        {"equipamento_id": [float("nan")], "tipo_nome": [tipo]}
    )


class GarantirInsumosTests(unittest.TestCase):
    def test_cria_produto_com_nome_limpo(self):
        engine = _nova_engine()
        _objeto(engine)._garantir_insumos(_df("MOUSE"))
        with engine.connect() as conn:
            nome = conn.execute(
                text("SELECT name FROM products")
            ).scalar()
        self.assertEqual(nome, "MOUSE")

    def test_idempotente_nao_duplica(self):
        engine = _nova_engine()
        obj = _objeto(engine)
        obj._garantir_insumos(_df("MOUSE"))
        obj._garantir_insumos(_df("MOUSE"))
        with engine.connect() as conn:
            n_prod = conn.execute(text("SELECT COUNT(*) FROM products")).scalar()
            n_item = conn.execute(
                text("SELECT COUNT(*) FROM product_items")
            ).scalar()
        self.assertEqual(n_prod, 1)
        self.assertEqual(n_item, 1)

    def test_tolera_linha_legada_prefixada(self):
        engine = _nova_engine()
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO types (name, is_kit, created_at, updated_at) "
                "VALUES ('MOUSE', 0, '2026-01-01', '2026-01-01')"
            ))
            conn.execute(text(
                "INSERT INTO products (name, type_id, is_asset, created_at, updated_at) "
                "VALUES ('INSUMO - MOUSE', 1, 0, '2026-01-01', '2026-01-01')"
            ))
        _objeto(engine)._garantir_insumos(_df("MOUSE"))
        with engine.connect() as conn:
            n_prod = conn.execute(text("SELECT COUNT(*) FROM products")).scalar()
            nomes = [r[0] for r in conn.execute(text("SELECT name FROM products"))]
        self.assertEqual(n_prod, 1)
        self.assertEqual(nomes, ["INSUMO - MOUSE"])


if __name__ == "__main__":
    unittest.main()

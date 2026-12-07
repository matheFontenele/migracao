import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from importar_delta_movimentos import (
    DISCARD,
    NEW,
    Planner,
    creation_date,
    equipment_choice,
    load_delta,
    mark_insertable,
    normalize,
    normalize_number,
    status_equipamento_insercao,
    reconciliar_movimentos_pendentes_delta,
)


class EquipmentChoiceTests(unittest.TestCase):
    def test_serial_disambiguation(self):
        rows = [{"id": 1, "number": 5, "serial_number": "A"},
                {"id": 2, "number": 5, "serial_number": "B"}]
        chosen, status, _, _ = equipment_choice({"number": 5, "serial_number": "B"}, rows)
        self.assertEqual((chosen["id"], status), (2, "matched"))

    def test_duplicate_number_without_serial_blocked(self):
        rows = [{"id": 1, "number": 5}, {"id": 2, "number": 5}]
        _, status, _, _ = equipment_choice({"number": 5}, rows)
        self.assertEqual(status, "blocked")

    def test_unique_number_is_review_not_autoaccepted(self):
        rows = [{"id": 1, "number": 5, "serial_number": "A"}]
        _, status, confidence, _ = equipment_choice({"number": 5}, rows)
        self.assertEqual((status, confidence), ("candidate_review", "low"))

    def test_number_missing_is_new(self):
        _, status, _, _ = equipment_choice({"number": None}, [])
        self.assertEqual(status, "new")

    def test_number_normalization(self):
        self.assertEqual(normalize_number("106284.0"), "106284")
        self.assertEqual(normalize(" ab-001 / Á "), "AB001A")


class CreationDateTests(unittest.TestCase):
    def test_equipment_history_uses_occurred_at(self):
        row = {"created_at": "2026-01-01", "occurred_at": "2026-11-06 10:00:00"}
        self.assertEqual(creation_date("equipment_history", row), date(2026, 11, 6))


class StatusEquipamentoInsercaoTests(unittest.TestCase):
    """Equipamento excluído na origem entra como BAIXADO, não com o status antigo."""

    def test_excluido_na_origem_entra_baixado(self):
        self.assertEqual(
            status_equipamento_insercao(
                {"status_id": 1, "deleted_at": "2026-11-09 20:02:46"}),
            9,
        )

    def test_ativo_mantem_status_da_origem(self):
        self.assertEqual(
            status_equipamento_insercao({"status_id": 2, "deleted_at": None}), 2)


class PlannerTests(unittest.TestCase):
    def make(self, lookups=None, fks=None, nullables=None):
        return Planner(lookups or {}, fks or {}, nullables or {})

    def test_dimension_missing_blocks(self):
        p = self.make(lookups={"customers": []},
                      fks={"movements": {"recipient_customer_id": "customers"}})
        value, missing = p.resolve_fk("movements", "recipient_customer_id", 99)
        self.assertTrue(missing)
        self.assertIsNone(value)

    def test_dimension_existing_maps(self):
        p = self.make(lookups={"customers": [{"id": 48, "deleted_at": None}]})
        value, missing = p.resolve_fk("movements", "recipient_customer_id", 48)
        self.assertEqual((value, missing), (48, False))

    def test_local_id_fallback_maps_pre_existing_entity(self):
        p = self.make(lookups={"equipments": [{"id": 140774, "deleted_at": None}]})
        value, missing = p.resolve_fk("equipment_history", "equipment_id", 140774)
        self.assertEqual((value, missing), (140774, False))

    def test_address_ambiguity_blocks(self):
        p = self.make(lookups={"addresses": [
            {"id": 1, "addressable_type": "customer", "addressable_id": 4, "deleted_at": None},
            {"id": 2, "addressable_type": "customer", "addressable_id": 4, "deleted_at": None},
        ]})
        address, why = p.customer_address(4)
        self.assertIsNone(address)
        self.assertIn("multiple", why)

    def test_unmapped_not_null_fk_blocks(self):
        p = self.make(fks={"movement_items": {"movement_id": "movements"}},
                      nullables={"movement_items": set()})
        _, blocking, nulled = p.apply_fks("movement_items", {"movement_id": 999})
        self.assertEqual(blocking, ["movement_id"])
        self.assertEqual(nulled, [])

    def test_nullable_fk_is_nulled(self):
        p = self.make(fks={"movement_items": {"shipment_item_id": "shipment_items"}},
                      nullables={"movement_items": {"shipment_item_id"}})
        resolved, blocking, nulled = p.apply_fks("movement_items", {"shipment_item_id": 999})
        self.assertEqual((resolved["shipment_item_id"], blocking, nulled),
                         (None, [], ["shipment_item_id"]))

    def test_child_of_new_parent_is_plannable(self):
        p = self.make(fks={"movement_items": {"movement_id": "movements"}},
                      nullables={"movement_items": set()})
        p.map[("movements", 1)] = NEW
        p.insertable_ids["movement_items"].add(10)
        p._plan_child("movement_items", {"id": 10, "movement_id": 1},
                      "movements", "movement_id")
        self.assertEqual(p.status[("movement_items", 10)], "new")

    def test_child_of_missing_parent_is_blocked(self):
        p = self.make(fks={"movement_items": {"movement_id": "movements"}},
                      nullables={"movement_items": set()})
        p.map[("movements", 1)] = None  # pai sem mapa
        p.insertable_ids["movement_items"].add(10)
        p._plan_child("movement_items", {"id": 10, "movement_id": 1},
                      "movements", "movement_id")
        self.assertEqual(p.status[("movement_items", 10)], "blocked")

    def test_child_with_pending_parent_waits(self):
        p = self.make(fks={"movement_items": {"movement_id": "movements"}},
                      nullables={"movement_items": set()})
        p.insertable_ids["movement_items"].add(10)
        p._plan_child("movement_items", {"id": 10, "movement_id": 1},
                      "movements", "movement_id")
        self.assertNotIn(("movement_items", 10), p.map)

    def test_product_item_code_collision_blocks(self):
        p = self.make(lookups={"product_items": [
            {"id": 1, "code": "X", "deleted_at": None},
            {"id": 2, "code": "X", "deleted_at": None},
        ]})
        p._ensure_product_items({"id": 9, "code": "X"})
        self.assertEqual(p.status[("product_items", 9)], "blocked")

    def test_product_matches_by_name_not_by_id(self):
        """Id igual nao basta: a producao tem produtos que colidem com ids locais."""
        p = self.make(lookups={"products": [
            {"id": 4805, "name": "SUPORTE DE MONITOR FIXAR TINY PC", "deleted_at": None},
        ]})
        p._ensure_products({"id": 4805, "name": "ADESIVO ADI FITA"})
        self.assertEqual(p.map[("products", 4805)], NEW)

    def test_product_same_name_different_id_matches(self):
        p = self.make(lookups={"products": [
            {"id": 4695, "name": "SUPORTE  DE MONITOR  FIXAR TINY PC", "deleted_at": None},
        ]})
        p._ensure_products({"id": 4805, "name": "SUPORTE DE MONITOR FIXAR TINY PC"})
        self.assertEqual(p.map[("products", 4805)], 4695)

    def test_product_item_matches_stock_block_by_combination(self):
        p = self.make(
            lookups={
                "addresses": [{"id": 1, "deleted_at": None}],
                "product_items": [
                    {"id": 100, "product_id": 7, "category_id": 1, "condition_id": 1,
                     "address_id": 1, "location_id": None, "organization_id": 1115,
                     "code": "9000001", "deleted_at": None},
                ],
            },
            fks={"product_items": {"product_id": "products", "address_id": "addresses",
                                   "location_id": "locations"}},
        )
        p.map[("products", 7)] = 7
        p._ensure_product_items({
            "id": 70434, "product_id": 7, "category_id": 1, "condition_id": 1,
            "address_id": 1, "location_id": None, "organization_id": 1115,
            "code": "478328"})
        self.assertEqual(p.map[("product_items", 70434)], 100)


class ShipmentMovementLinkTests(unittest.TestCase):
    """Vinculo envio x movimento importado pelo delta de producao."""

    def make(self, lookups=None):
        p = Planner(lookups or {}, {}, {})
        p.build_indexes()
        return p

    def test_item_key_is_shipment_and_movement(self):
        self.assertEqual(
            Planner.item_key("shipment_movements", {"shipment_id": 4, "movement_id": 9}),
            (4, 9))

    def test_new_parents_generate_new_link(self):
        p = self.make()
        p.rows["shipment_movements"] = [{"id": 1, "shipment_id": 10, "movement_id": 20}]
        p.map[("shipments", 10)] = NEW
        p.map[("movements", 20)] = NEW
        p.insertable_ids["shipment_movements"].add(1)
        p.match_shipment_movements()
        self.assertEqual(p.map[("shipment_movements", 1)], NEW)
        self.assertEqual(p.status[("shipment_movements", 1)], "new")

    def test_pending_parent_waits(self):
        p = self.make()
        p.rows["shipment_movements"] = [{"id": 1, "shipment_id": 10, "movement_id": 20}]
        p.map[("shipments", 10)] = NEW  # movimento ainda sem mapa
        p.insertable_ids["shipment_movements"].add(1)
        p.match_shipment_movements()
        self.assertNotIn(("shipment_movements", 1), p.map)

    def test_existing_local_pair_is_matched(self):
        p = self.make(lookups={"shipment_movements": [
            {"id": 77, "shipment_id": 90386, "movement_id": 41032, "deleted_at": None},
        ]})
        p.rows["shipment_movements"] = [{"id": 5, "shipment_id": 1, "movement_id": 2}]
        p.map[("shipments", 1)] = 90386
        p.map[("movements", 2)] = 41032
        p.insertable_ids["shipment_movements"].add(5)
        p.match_shipment_movements()
        self.assertEqual(p.map[("shipment_movements", 5)], 77)
        self.assertEqual(p.status[("shipment_movements", 5)], "matched")

    def test_local_parents_without_link_are_skipped(self):
        p = self.make()
        p.rows["shipment_movements"] = [{"id": 5, "shipment_id": 1, "movement_id": 2}]
        p.map[("shipments", 1)] = 90386
        p.map[("movements", 2)] = 41032
        p.match_shipment_movements()
        self.assertEqual(p.status[("shipment_movements", 5)], "skipped")

    def test_blocked_parent_blocks_link(self):
        p = self.make()
        p.rows["shipment_movements"] = [{"id": 5, "shipment_id": 1, "movement_id": 2}]
        p.map[("shipments", 1)] = DISCARD
        p.map[("movements", 2)] = NEW
        p.insertable_ids["shipment_movements"].add(5)
        p.match_shipment_movements()
        self.assertEqual(p.status[("shipment_movements", 5)], "blocked")

    def test_load_children_brings_links_of_new_shipments(self):
        p = self.make()
        rows = {
            "shipment_items": [{"id": 1, "shipment_id": 10, "movement_item_id": 100}],
            "movement_items": [{"id": 100, "movement_id": 20}],
            "shipments": [{"id": 10}, {"id": 99}],
            "shipment_movements": [
                {"id": 1, "shipment_id": 10, "movement_id": 20},
                {"id": 2, "shipment_id": 99, "movement_id": 30},
            ],
        }
        p.insertable_ids["movements"].add(20)
        p.load_children(rows)
        self.assertEqual([r["id"] for r in p.rows["shipment_movements"]], [1])

    def test_mark_insertable_marks_links_of_new_shipments(self):
        p = self.make()
        p.rows["movements"] = [{"id": 20}]
        p.rows["movement_items"] = [{"id": 100, "movement_id": 20}]
        p.rows["shipment_items"] = [{"id": 1, "shipment_id": 10, "movement_item_id": 100}]
        p.rows["shipments"] = [{"id": 10}]
        p.rows["shipment_movements"] = [
            {"id": 1, "shipment_id": 10, "movement_id": 20},
            {"id": 2, "shipment_id": 99, "movement_id": 20},
        ]
        p.map[("movements", 20)] = NEW
        mark = mark_insertable(p)
        self.assertEqual(mark["shipment_movements"], {1})


class WindowTests(unittest.TestCase):
    def write_delta(self, entries):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(entries, handle)
        handle.close()
        self.addCleanup(Path(handle.name).unlink, missing_ok=True)
        return handle.name

    def test_window_is_inclusive_and_updated_only_is_out_of_scope(self):
        entries = [
            {"tabela": "movements", "registro_json": {"id": 1, "created_at": "2026-11-04 00:00:00"}},
            {"tabela": "movements", "registro_json": {"id": 2, "created_at": "2026-11-12 23:59:59"}},
            {"tabela": "movements", "registro_json": {"id": 3, "created_at": "2026-11-13 00:00:00"}},
            {"tabela": "movements", "registro_json": {"id": 4, "created_at": "2026-10-01", "updated_at": "2026-11-06"}},
            {"tabela": "audit_logs", "registro_json": {"action": "update"}},
        ]
        _, rows, updated_only, excluded, audit = load_delta(
            self.write_delta(entries), date(2026, 11, 4), date(2026, 11, 12)
        )
        self.assertEqual([r["id"] for r in rows["movements"]], [1, 2])
        self.assertEqual(updated_only["movements"], 1)
        self.assertEqual(excluded["movements"], 1)
        self.assertEqual(audit["update"], 1)


class DeltaMovementReconciliationTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as conn:
            for ddl in (
                "CREATE TABLE movements (id INTEGER PRIMARY KEY, movement_date TEXT, status_id INTEGER, deleted_at TEXT)",
                "CREATE TABLE movement_items (id INTEGER PRIMARY KEY, movement_id INTEGER, equipment_id INTEGER, status_id INTEGER, deleted_at TEXT)",
                "CREATE TABLE shipments (id INTEGER PRIMARY KEY, status_id INTEGER, deleted_at TEXT)",
                "CREATE TABLE shipment_items (id INTEGER PRIMARY KEY, shipment_id INTEGER, movement_item_id INTEGER, status_id INTEGER, deleted_at TEXT)",
                "CREATE TABLE volume_items (id INTEGER PRIMARY KEY, movement_item_id INTEGER, canceled_at TEXT)",
            ):
                conn.exec_driver_sql(ddl)
            conn.exec_driver_sql("INSERT INTO movements VALUES (10,'2026-01-01',1,NULL),(20,'2026-01-02',2,NULL),(30,'2025-12-31',2,NULL)")
            conn.exec_driver_sql("INSERT INTO movement_items VALUES (100,10,7,1,NULL),(200,20,7,3,NULL),(300,30,8,3,NULL)")
            conn.exec_driver_sql("INSERT INTO shipments VALUES (1,2,NULL)")
            conn.exec_driver_sql("INSERT INTO shipment_items VALUES (1,1,200,2,NULL),(2,1,300,2,NULL)")
            conn.exec_driver_sql("INSERT INTO volume_items VALUES (1,100,NULL)")

    def tearDown(self):
        self.engine.dispose()

    def test_later_delivered_retires_candidate_and_cancels_exact_volume(self):
        with self.engine.begin() as conn:
            retired = reconciliar_movimentos_pendentes_delta(conn, [10])
            self.assertEqual(retired, [(10, 100, 7)])
            self.assertIsNotNone(conn.exec_driver_sql("SELECT deleted_at FROM movement_items WHERE id=100").scalar())
            self.assertIsNotNone(conn.exec_driver_sql("SELECT canceled_at FROM volume_items WHERE id=1").scalar())
            self.assertEqual(conn.exec_driver_sql("SELECT status_id FROM movements WHERE id=10").scalar(), 4)

    def test_non_later_delivery_does_not_retire(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE movements SET movement_date='2025-12-31' WHERE id=20")
            reconciliar_movimentos_pendentes_delta(conn, [10])
            self.assertIsNone(conn.exec_driver_sql("SELECT deleted_at FROM movement_items WHERE id=300").scalar())
            self.assertIsNone(conn.exec_driver_sql("SELECT deleted_at FROM movement_items WHERE id=100").scalar())

    def test_active_shipment_item_preserves_candidate(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO shipment_items VALUES (3,1,100,1,NULL)")
            self.assertEqual(reconciliar_movimentos_pendentes_delta(conn, [10]), [])
            self.assertIsNone(conn.exec_driver_sql("SELECT deleted_at FROM movement_items WHERE id=100").scalar())

    def test_other_active_item_keeps_movement_status(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO movement_items VALUES (101,10,99,1,NULL)")
            reconciliar_movimentos_pendentes_delta(conn, [10])
            self.assertEqual(conn.exec_driver_sql("SELECT status_id FROM movements WHERE id=10").scalar(), 1)
            self.assertIsNone(conn.exec_driver_sql("SELECT deleted_at FROM movement_items WHERE id=101").scalar())

    def test_rerun_is_noop(self):
        with self.engine.begin() as conn:
            self.assertEqual(len(reconciliar_movimentos_pendentes_delta(conn, [10])), 1)
            self.assertEqual(reconciliar_movimentos_pendentes_delta(conn, [10]), [])


if __name__ == "__main__":
    unittest.main()

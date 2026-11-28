import unittest

from importar_delta_movimentos import DISCARD, NEW, Planner, equip_sem_tombo_key


def equip(id_, number=None, product_item=5014, criado="2026-11-06 18:17:24",
          serial=None, deleted_at=None):
    return {"id": id_, "number": number, "product_item_id": product_item,
            "created_at": criado, "serial_number": serial, "deleted_at": deleted_at}


def planner(locais, origens, produtos=(5014,)):
    """Planner minimo: produtos ja traduzidos para o id local (identidade)."""
    p = Planner({"equipments": locais}, fks={}, nullables={})
    for produto in produtos:
        p.map[("product_items", produto)] = produto
    p.build_indexes()
    p.rows["equipments"] = origens
    p.match_equipments()
    return p


class EquipamentoSemTomboTests(unittest.TestCase):
    """Producao cria lotes sem tombo; o delta nao pode recriar o lote a cada rodada."""

    def test_chave_usa_produto_criacao_e_serie(self):
        self.assertEqual(equip_sem_tombo_key(equip(1, serial=" ab 12 ")),
                         (5014, "2026-11-06 18:17:24", "AB12"))
        self.assertEqual(equip_sem_tombo_key(equip(1), 7001),
                         (7001, "2026-11-06 18:17:24", ""))
        self.assertIsNone(equip_sem_tombo_key(equip(1, product_item=None)))
        self.assertIsNone(equip_sem_tombo_key(equip(1, criado=None)))
        # produto ainda nao traduzido (NEW) nao serve de chave
        self.assertIsNone(equip_sem_tombo_key(equip(1), NEW))

    def test_reaproveita_copias_locais_na_ordem_dos_ids(self):
        p = planner([equip(12), equip(10), equip(11)], [equip(901), equip(902)])
        self.assertEqual(p.map[("equipments", 901)], 10)
        self.assertEqual(p.map[("equipments", 902)], 11)
        self.assertEqual(p.status[("equipments", 901)], "matched")

    def test_so_o_excedente_vira_novo(self):
        p = planner([equip(10), equip(11)], [equip(901), equip(902), equip(903)])
        self.assertEqual(p.map[("equipments", 901)], 10)
        self.assertEqual(p.map[("equipments", 902)], 11)
        self.assertEqual(p.map[("equipments", 903)], NEW)

    def test_ignora_copia_apagada_e_chave_diferente(self):
        p = planner([equip(10, deleted_at="2026-11-07")],
                    [equip(901), equip(902, criado="2026-11-06 18:17:25")])
        self.assertEqual(p.map[("equipments", 901)], NEW)
        self.assertEqual(p.map[("equipments", 902)], NEW)

    def test_tombo_continua_tendo_prioridade(self):
        p = planner([equip(10, number="48704"), equip(11)],
                    [equip(901, number="48704", product_item=9999)])
        self.assertEqual(p.map[("equipments", 901)], 10)

    def test_produto_diferente_nao_casa(self):
        p = planner([equip(10)], [equip(901, product_item=7777)], produtos=(5014,))
        self.assertEqual(p.map[("equipments", 901)], NEW)

    def test_equipamento_ja_apagado_na_producao_nao_e_criado(self):
        p = planner([], [equip(901, criado="2026-11-09 20:01:32",
                               deleted_at="2026-11-09 20:02:46")])
        self.assertEqual(p.map[("equipments", 901)], DISCARD)
        self.assertEqual(p.status[("equipments", 901)], "discarded")


if __name__ == "__main__":
    unittest.main()

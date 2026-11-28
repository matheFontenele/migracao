import unittest
from types import SimpleNamespace

from importar_delta_movimentos import DISCARD, NEW, movimentos_locais_do_delta


def planner(rows, mapping, extras=None):
    return SimpleNamespace(rows={"movements": rows}, extras={"movements": extras or []},
                           map=mapping)


class MovimentosLocaisDoDeltaTests(unittest.TestCase):
    def test_apenas_ids_locais_reais(self):
        p = planner(
            [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}, {"id": 5}],
            {("movements", 1): 501, ("movements", 2): NEW, ("movements", 3): DISCARD,
             ("movements", 4): None, ("movements", 5): 502},
        )
        self.assertEqual(movimentos_locais_do_delta(p), [501, 502])

    def test_inclui_extras_e_deduplica(self):
        p = planner([{"id": 1}], {("movements", 1): 501}, extras=[{"id": 1}, {"id": 9}])
        p.map[("movements", 9)] = 501
        self.assertEqual(movimentos_locais_do_delta(p), [501])

    def test_sem_movimentos(self):
        self.assertEqual(movimentos_locais_do_delta(planner([], {})), [])


if __name__ == "__main__":
    unittest.main()

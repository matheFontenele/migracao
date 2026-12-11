"""Testes da atualização diária: parsing dos vínculos legado -> novo."""
import unittest

from atualizacao.diff import KINDS_MOVIMENTO
from atualizacao.estado import extrair_vinculos
from atualizacao.equipamentos_diaria import _remap_id_legado


class TestVinculos(unittest.TestCase):
    def test_aluguel(self):
        self.assertEqual(
            extrair_vinculos("Gerado por migração: registro legado 562532"),
            [("aluguel", 562532)])

    def test_aluguel_passado(self):
        self.assertEqual(
            extrair_vinculos(
                "Aluguel Passado - Origem da Substituição: 116996"),
            [("aluguel_historico", 116996)])

    def test_substituicao_com_envio(self):
        self.assertEqual(
            extrair_vinculos(
                "Substituição Legado: 2 (devolução 116998 / envio 116999)"),
            [("substituicao", 2), ("substituicao_dev", 116998),
             ("substituicao_env", 116999)])

    def test_substituicao_sem_envio(self):
        self.assertEqual(
            extrair_vinculos("Substituição Legado: 5 (devolução 117012)"),
            [("substituicao", 5), ("substituicao_dev", 117012)])

    def test_sem_vinculo(self):
        self.assertEqual(extrair_vinculos("Migração: Devolução"), [])

    def test_kinds_nao_incluem_id_de_substituicao(self):
        # ids de aluguel_substituicao colidem com ids de aluguel_movimento
        self.assertNotIn("substituicao", KINDS_MOVIMENTO)
        self.assertNotIn("substituicao_envio", KINDS_MOVIMENTO)
        self.assertIn("substituicao_env", KINDS_MOVIMENTO)


class TestRemapIdLegado(unittest.TestCase):
    """Diária: id do refatorado por equipamento do legado (vínculo = tombo)."""

    def test_id_legado_livre_e_mantido(self):
        self.assertEqual(
            _remap_id_legado([10, 11, 12], existentes={1, 2, 3}),
            {10: 10, 11: 11, 12: 12})

    def test_colisao_usa_proximo_id_livre(self):
        # 10 e 12 já ocupados por equipamentos do app (ex.: monitores)
        remap = _remap_id_legado([10, 11, 12], existentes={10, 12})
        self.assertEqual(remap[11], 11)          # livre -> mantém
        self.assertNotIn(remap[10], (10, 12))    # colisão -> novo
        self.assertNotIn(remap[12], (10, 12))
        self.assertEqual(sorted(remap.values()), sorted({11, 13, 14}))

    def test_sem_existentes_mantem_tudo(self):
        self.assertEqual(
            _remap_id_legado([5, 6], existentes=set()), {5: 5, 6: 6})


if __name__ == "__main__":
    unittest.main()
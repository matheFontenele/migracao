import unittest

from cadastros.contratos.importar_contratos_json import (
    _resolver_por_equivalencia,
    _selecionar_cliente,
)


def _por_chave(*linhas):
    indice = {}
    for id_, alias, org in linhas:
        indice.setdefault(alias, []).append(
            {'id': id_, 'alias': alias, 'parent_id': None, 'organization_id': org}
        )
    return indice


class AliasEquivalenciaTests(unittest.TestCase):
    """Alias do JSON resolvido quando o customer foi consolidado no merge."""

    def test_resolve_nome_consolidado(self):
        por_chave = _por_chave(
            (10, 'SECRETARIA DE SAUDE DO MUNICIPIO DE QUIXADA', 1115),
        )

        linha, aviso = _resolver_por_equivalencia(
            por_chave, 'SEC. DE SAUDE - QUIXADA', 1115
        )

        self.assertEqual(linha['id'], 10)
        self.assertIn('equivalência', aviso)

    def test_prefere_mesma_organizacao(self):
        por_chave = _por_chave(
            (10, 'GABINETE DO PREFEITO - QUIXADA', 1115),
            (20, 'GABINETE DO PREFEITO - QUIXADA', 1122),
        )

        linha, _ = _resolver_por_equivalencia(
            por_chave, 'GABINETE DO PREFEITO DO MUNICIPIO DE QUIXADA', 1122
        )

        self.assertEqual(linha['id'], 20)

    def test_sem_equivalente_devolve_none(self):
        por_chave = _por_chave((10, 'SECRETARIA DE SAUDE', 1115))

        linha, aviso = _resolver_por_equivalencia(
            por_chave, 'SECRETARIA DE EDUCACAO', 1115
        )

        self.assertIsNone(linha)
        self.assertIsNone(aviso)

    def test_selecionar_cliente_usa_equivalencia_como_aviso(self):
        por_chave = _por_chave(
            (10, 'SECRETARIA DE SAUDE MUNICIPIO DE CAMOCIM', 1115),
        )
        erros, avisos = [], []

        linha, origem = _selecionar_cliente(
            por_chave, 'SECRETARIA DE SAUDE DO MUNICIPIO DE CAMOCIM-CE',
            1115, 'recipient_aliases', erros, avisos,
        )

        self.assertEqual(linha['id'], 10)
        self.assertEqual(origem, 'equivalencia')
        self.assertEqual(erros, [])
        self.assertTrue(avisos)


if __name__ == '__main__':
    unittest.main()

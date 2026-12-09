import unittest

import pandas as pd

from cadastros.clientes.migracao_cliente import (
    CLIENTES_RAIZ_EM_PREFEITURA,
    MESCLAGENS_PREFEITURA,
    MigracaoClientes,
)


class UnificarPrefeiturasTests(unittest.TestCase):
    """Prefeituras repetidas no legado viram uma única raiz no refatorado."""

    def setUp(self):
        self.obj = MigracaoClientes(engine_new=None, engine_legado=None)

    @staticmethod
    def _df(linhas):
        return pd.DataFrame(linhas)

    def test_taua_39_e_77_viram_uma_raiz(self):
        df = self._df([
            {'ID_PREFEITURA': 39, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE TAUA',
             'ID_SECRETARIA': 342, 'SECRETARIA': 'SEC. DE FINANCAS - TAUA',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 77, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE TAUA',
             'ID_SECRETARIA': 556, 'SECRETARIA': 'SECRETARIA DE EDUCACAO DE TAUA',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [39, 39])
        self.assertEqual(
            resultado['PREFEITURA'].tolist(),
            ['PREFEITURA MUNICIPAL DE TAUA', 'PREFEITURA MUNICIPAL DE TAUA'],
        )
        self.assertTrue(resultado['ID_SECRETARIA'].isna().all())
        self.assertTrue(resultado['SECRETARIA'].isna().all())
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_taua_nao_afeta_outras_prefeituras(self):
        df = self._df([
            {'ID_PREFEITURA': 39, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE TAUA',
             'ID_SECRETARIA': 342, 'SECRETARIA': 'SEC. DE FINANCAS - TAUA',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 312, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE TAUÁ',
             'ID_SECRETARIA': 1701, 'SECRETARIA': 'GABINETE DO PREFEITO',
             'ORGANIZACAO': 1311},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [39, 312])
        self.assertEqual(resultado.iloc[1]['ID_SECRETARIA'], 1701)
        self.assertEqual(resultado.iloc[1]['ORGANIZACAO'], 1311)

    def test_aquiraz_27_e_57_viram_uma_raiz(self):
        df = self._df([
            {'ID_PREFEITURA': 27, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE AQUIRAZ',
             'ID_SECRETARIA': 1183, 'SECRETARIA': 'GABINETE DO PREFEITO',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 57, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE AQUIRAZ',
             'ID_SECRETARIA': 474, 'SECRETARIA': 'GABINETE DO PREFEITO-NL',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [27, 27])
        self.assertTrue(resultado['ID_SECRETARIA'].isna().all())
        self.assertTrue(resultado['SECRETARIA'].isna().all())
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_cliente_raiz_903_entra_na_prefeitura_de_aquiraz(self):
        df = self._df([
            {'id_clean': 903, 'ID_CLIENTE': 903,
             'CLIENTE': 'PREFEITURA MUNICIPAL DE AQUIRAZ',
             'ID_PREFEITURA': None, 'PREFEITURA': None,
             'ID_SECRETARIA': None, 'SECRETARIA': None,
             'ORGANIZACAO': 1115},
        ])

        anexado = self.obj._anexar_clientes_raiz_a_prefeitura(df)
        resultado = self.obj._unificar_prefeituras(anexado)

        self.assertEqual(resultado.iloc[0]['ID_PREFEITURA'], 27)
        self.assertEqual(
            resultado.iloc[0]['PREFEITURA'], 'PREFEITURA MUNICIPAL DE AQUIRAZ')
        self.assertIsNone(resultado.iloc[0]['ID_SECRETARIA'])
        self.assertEqual(resultado.iloc[0]['ORGANIZACAO'], 1115)

    def test_cliente_raiz_nao_sobrescreve_hierarquia_existente(self):
        df = self._df([
            {'id_clean': 903, 'ID_CLIENTE': 903,
             'CLIENTE': 'PREFEITURA MUNICIPAL DE AQUIRAZ',
             'ID_PREFEITURA': 57, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE AQUIRAZ',
             'ID_SECRETARIA': 474, 'SECRETARIA': 'GABINETE DO PREFEITO',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._anexar_clientes_raiz_a_prefeitura(df)

        self.assertEqual(resultado.iloc[0]['ID_PREFEITURA'], 57)
        self.assertEqual(resultado.iloc[0]['ID_SECRETARIA'], 474)

    def test_ico_37_e_292_viram_uma_raiz_preservando_setores(self):
        df = self._df([
            {'ID_PREFEITURA': 37, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE ICO',
             'ID_SECRETARIA': 377, 'SECRETARIA': 'SECRETARIA DE SAUDE - ICO',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 292, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE ICÓ',
             'ID_SECRETARIA': 1240,
             'SECRETARIA': 'SECRETARIA MUNICIPAL DE EDUCACAO DO MUNICIPIO DE ICÓ',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [292, 292])
        self.assertEqual(
            resultado['PREFEITURA'].tolist(),
            ['PREFEITURA MUNICIPAL DE ICÓ', 'PREFEITURA MUNICIPAL DE ICÓ'],
        )
        # Setores das duas organizações sobrevivem: os contratos da MOREIA
        # apontam para os setores da 292 e os da AS_SISTEMAS para os da 37.
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [377, 1240])
        self.assertEqual(
            resultado['SECRETARIA'].tolist(),
            ['SECRETARIA DE SAUDE - ICO',
             'SECRETARIA MUNICIPAL DE EDUCACAO DO MUNICIPIO DE ICÓ'],
        )
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1122, 1122])

    def test_configuracao_ico(self):
        config = MESCLAGENS_PREFEITURA['ICO']
        self.assertEqual(config['ids'], (37, 292))
        self.assertEqual(config['id_alvo'], 292)
        self.assertEqual(config['nome_alvo'], 'PREFEITURA MUNICIPAL DE ICÓ')
        self.assertEqual(config['organizacao_alvo'], 1122)
        self.assertTrue(config['preservar_hierarquia'])

    def test_acopiara_33_e_103_viram_uma_raiz(self):
        df = self._df([
            {'ID_PREFEITURA': 33, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE ACOPIARA',
             'ID_SECRETARIA': 252, 'SECRETARIA': 'GABINETE DO PREFEITO - ACOPIARA',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 103, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE ACOPIARA',
             'ID_SECRETARIA': 594,
             'SECRETARIA': 'GABINETE DO PREFEITO DO MUN. DE ACOPIARA-NL',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [33, 33])
        self.assertEqual(
            resultado['PREFEITURA'].tolist(),
            ['PREFEITURA MUNICIPAL DE ACOPIARA'] * 2,
        )
        # preservar_hierarquia: as secretarias continuam existindo (contratos
        # dos dois órgãos apontam para elas).
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [252, 594])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_acopiara_2026_406_e_407_viram_uma_raiz(self):
        df = self._df([
            {'ID_PREFEITURA': 406,
             'PREFEITURA': 'PREFEITURA MUNICIPAL DE ACOPIARA 2026',
             'ID_SECRETARIA': 1901, 'SECRETARIA': 'PROCURADORIA 2026',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 407,
             'PREFEITURA': 'PREFEITURA MUNICIPAL DE ACOPIARA 2026',
             'ID_SECRETARIA': 1902, 'SECRETARIA': 'SEC. DE AGRICULTURA 2026',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [407, 407])
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [1901, 1902])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1122, 1122])

    def test_configuracao_acopiara(self):
        config = MESCLAGENS_PREFEITURA['ACOPIARA']
        self.assertEqual(config['ids'], (33, 103))
        self.assertEqual(config['id_alvo'], 33)
        self.assertEqual(config['nome_alvo'], 'PREFEITURA MUNICIPAL DE ACOPIARA')
        self.assertEqual(config['organizacao_alvo'], 1115)
        self.assertTrue(config['preservar_hierarquia'])

        config_2026 = MESCLAGENS_PREFEITURA['ACOPIARA_2026']
        self.assertEqual(config_2026['ids'], (406, 407))
        self.assertEqual(config_2026['id_alvo'], 407)
        self.assertEqual(config_2026['nome_alvo'],
                         'PREFEITURA MUNICIPAL DE ACOPIARA 2026')
        self.assertEqual(config_2026['organizacao_alvo'], 1122)
        self.assertTrue(config_2026['preservar_hierarquia'])

    def test_configuracao_taua(self):
        config = MESCLAGENS_PREFEITURA['TAUA']
        self.assertEqual(config['ids'], (39, 77))
        self.assertEqual(config['id_alvo'], 39)
        self.assertEqual(config['organizacao_alvo'], 1115)

    def test_configuracao_aquiraz(self):
        config = MESCLAGENS_PREFEITURA['AQUIRAZ']
        self.assertEqual(config['ids'], (27, 57))
        self.assertEqual(config['id_alvo'], 27)
        self.assertEqual(config['nome_alvo'], 'PREFEITURA MUNICIPAL DE AQUIRAZ')
        self.assertEqual(config['organizacao_alvo'], 1115)

    def test_clientes_raiz_repetidos_mapeados(self):
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[903], 27)
        # Clones de prefeituras criados a partir de clientes sem setor.
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[11568], 3)   # Camocim
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[300], 88)    # Aratuba
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[470], 61)    # Beberibe
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[165], 70)    # Guaramiranga
        self.assertEqual(CLIENTES_RAIZ_EM_PREFEITURA[472], 85)    # Maracanaú

    def test_configuracao_remanescentes_cross_org(self):
        esperado = {
            'CANINDE': ((16, 351), 16, 'PREFEITURA MUNICIPAL DE CANINDÉ', 1115),
            'CRATO': ((41, 63), 41, 'PREFEITURA MUNICIPAL DE CRATO', 1115),
            # 287 é a raiz já produzida por _unificar_sao_luis; só 346 entra
            # no grupo para não forçar a organização das secretarias 2026.
            'SAO_LUIS': ((346,), 287,
                         'PREFEITURA MUNICIPAL DE SÃO LUÍS', 1122),
            'MATO_GROSSO_DO_SUL': ((113, 291), 113,
                                   'PREFEITURA MUNICIPAL DE MATO GROSSO DO SUL',
                                   1122),
        }
        for rotulo, (ids, id_alvo, nome, org) in esperado.items():
            with self.subTest(rotulo=rotulo):
                config = MESCLAGENS_PREFEITURA[rotulo]
                self.assertEqual(config['ids'], ids)
                self.assertEqual(config['id_alvo'], id_alvo)
                if rotulo != 'SAO_LUIS':
                    self.assertIn(id_alvo, ids)
                self.assertEqual(config['nome_alvo'], nome)
                self.assertEqual(config['organizacao_alvo'], org)
                self.assertTrue(config['preservar_hierarquia'])

    def test_caninde_16_e_351_viram_uma_raiz_cross_org(self):
        df = self._df([
            {'ID_PREFEITURA': 16, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE CANINDÉ',
             'ID_SECRETARIA': 120, 'SECRETARIA': 'SEC. DE SAUDE - CANINDE',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 351, 'PREFEITURA': 'PREFEITURA DE CANINDÉ',
             'ID_SECRETARIA': 1500, 'SECRETARIA': 'GABINETE - CANINDE',
             'ORGANIZACAO': 1311},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [16, 16])
        # Hierarquia preservada: contratos do IP apontam para a secretaria 1500.
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [120, 1500])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_sao_luis_346_absorvido_por_287(self):
        df = self._df([
            {'ID_PREFEITURA': 287,
             'PREFEITURA': 'PREFEITURA MUNICIPAL DE SÃO LUÍS',
             'ID_SECRETARIA': 1200, 'SECRETARIA': 'SEC. DE SAUDE - SAO LUIS',
             'ORGANIZACAO': 1122},
            {'ID_PREFEITURA': 346, 'PREFEITURA': 'PM SÃO LUÍS',
             'ID_SECRETARIA': 1600, 'SECRETARIA': 'GABINETE - PM SAO LUIS',
             'ORGANIZACAO': 1311},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [287, 287])
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [1200, 1600])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1122, 1122])

    def test_configuracao_sao_luis_2026(self):
        config = MESCLAGENS_PREFEITURA['SAO_LUIS_2026']
        self.assertEqual(config['ids'], (411,))
        self.assertEqual(config['id_alvo'], 411)
        self.assertEqual(config['nome_alvo'],
                         'PREFEITURA MUNICIPAL DE SÃO LUÍS 2026')
        self.assertEqual(config['organizacao_alvo'], 1122)
        self.assertTrue(config['preservar_hierarquia'])

    def test_configuracao_organizacao_explicita(self):
        for rotulo in ('CAUCAIA', 'BARROQUINHA', 'TAUA', 'AQUIRAZ'):
            with self.subTest(rotulo=rotulo):
                self.assertEqual(
                    MESCLAGENS_PREFEITURA[rotulo]['organizacao_alvo'], 1115)

    def test_configuracao_prefeituras_da_varredura(self):
        """Config das 15 prefeituras repetidas achadas pela query de extração."""
        esperado = {
            'IGUATU': ((4, 66), 4, 'PREFEITURA MUNICIPAL DE IGUATU', 1115, False),
            'CAMOCIM': ((3, 78), 3, 'PREFEITURA MUNICIPAL DE CAMOCIM', 1115, True),
            'JUAZEIRO': ((47, 71), 71, 'PREFEITURA MUNICIPAL DE JUAZEIRO', 1122, True),
            'QUIXADA': ((36, 97), 36, 'PREFEITURA MUNICIPAL DE QUIXADÁ', 1115, True),
            'MARANGUAPE': ((49, 72), 49, 'PREFEITURA MUNICIPAL DE MARANGUAPE', 1115, True),
            'GRANJA': ((35, 80), 35, 'PREFEITURA MUNICIPAL DE GRANJA', 1115, True),
            'FORTALEZA': ((1, 296, 401), 1, 'PREFEITURA MUNICIPAL DE FORTALEZA', 1115, True),
            'BATURITE': ((60, 278), 60, 'PREFEITURA MUNICIPAL DE BATURITÉ', 1122, True),
            'ITAPIUNA': ((69, 372), 372, 'PREFEITURA MUNICIPAL DE ITAPIUNA', 1115, False),
            'REDENCAO': ((106, 417, 424), 106, 'PREFEITURA MUNICIPAL DE REDENÇÃO', 1122, True),
            'MARTINOPOLE': ((38, 73), 38, 'PREFEITURA MUNICIPAL DE MARTINOPOLE', 1115, False),
            'ARACOIABA': ((23, 59), 59, 'PREFEITURA MUNICIPAL DE ARACOIABA', 1122, True),
            'MONSENHOR_TABOSA': ((74, 284), 284, 'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115, True),
            'GUARAMIRANGA': ((70, 390), 70, 'PREFEITURA MUNICIPAL DE GUARAMIRANGA', 1122, False),
            'AMONTADA': ((383, 384), 383, 'PREFEITURA MUNICIPAL DE AMONTADA', 1115, False),
        }
        for rotulo, (ids, id_alvo, nome, org, preservar) in esperado.items():
            with self.subTest(rotulo=rotulo):
                config = MESCLAGENS_PREFEITURA[rotulo]
                self.assertEqual(config['ids'], ids)
                self.assertEqual(config['id_alvo'], id_alvo)
                self.assertIn(id_alvo, ids)
                self.assertEqual(config['nome_alvo'], nome)
                self.assertEqual(config['organizacao_alvo'], org)
                self.assertEqual(bool(config.get('preservar_hierarquia')), preservar)

    def test_prefeituras_da_varredura_nao_colidem(self):
        vistos = {}
        for rotulo, config in MESCLAGENS_PREFEITURA.items():
            for id_ in config['ids']:
                with self.subTest(rotulo=rotulo, id=id_):
                    self.assertNotIn(id_, vistos, f'{id_} repetido em {rotulo} e {vistos.get(id_)}')
                    vistos[id_] = rotulo

    def test_iguatu_achata_secretarias(self):
        df = self._df([
            {'ID_PREFEITURA': 4, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE IGUATU',
             'ID_SECRETARIA': 8, 'SECRETARIA': 'SECRETARIA DE SAUDE - IGUATU',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 66, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE IGUATU',
             'ID_SECRETARIA': 503, 'SECRETARIA': 'SECRETARIA DE SAUDE DO MUN. DE IGUATU',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [4, 4])
        self.assertEqual(resultado['PREFEITURA'].tolist(),
                         ['PREFEITURA MUNICIPAL DE IGUATU'] * 2)
        self.assertTrue(resultado['ID_SECRETARIA'].isna().all())
        self.assertTrue(resultado['SECRETARIA'].isna().all())
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_camocim_preserva_secretarias(self):
        df = self._df([
            {'ID_PREFEITURA': 3, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE CAMOCIM',
             'ID_SECRETARIA': 70, 'SECRETARIA': 'SEC. DE SAUDE - CAMOCIM',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 78, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE CAMOCIM',
             'ID_SECRETARIA': 401, 'SECRETARIA': 'SECRETARIA DE SAUDE DE CAMOCIM',
             'ORGANIZACAO': 1122},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [3, 3])
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [70, 401])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115])

    def test_fortaleza_tres_raizes_viram_uma(self):
        df = self._df([
            {'ID_PREFEITURA': 1, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE FORTALEZA',
             'ID_SECRETARIA': 12, 'SECRETARIA': 'SEC. DE SAUDE - FORTALEZA',
             'ORGANIZACAO': 1115},
            {'ID_PREFEITURA': 296, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE FORTALEZA',
             'ID_SECRETARIA': 1700, 'SECRETARIA': 'SECRETARIA DE EDUCACAO - FORTALEZA',
             'ORGANIZACAO': 1122},
            {'ID_PREFEITURA': 401, 'PREFEITURA': 'PREFEITURA MUNICIPAL DE FORTALEZA',
             'ID_SECRETARIA': 1800, 'SECRETARIA': 'GABINETE DO PREFEITO - FORTALEZA',
             'ORGANIZACAO': 1311},
        ])

        resultado = self.obj._unificar_prefeituras(df)

        self.assertEqual(resultado['ID_PREFEITURA'].tolist(), [1, 1, 1])
        self.assertEqual(resultado['ID_SECRETARIA'].tolist(), [12, 1700, 1800])
        self.assertEqual(resultado['ORGANIZACAO'].tolist(), [1115, 1115, 1115])


if __name__ == '__main__':
    unittest.main()

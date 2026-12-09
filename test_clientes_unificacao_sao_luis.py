import unittest

import pandas as pd

from cadastros.clientes.migracao_cliente import MigracaoClientes
from cadastros.clientes.migracao_cliente import SAO_LUIS_CONFIG


class UnificacaoSaoLuisTests(unittest.TestCase):
    def test_semusc_variantes_viram_um_unico_destino(self):
        df = pd.DataFrame({
            "id_clean": [4464, 4466, 10502, 10513, 11924, 9999],
            "CLIENTE": [
                "P M DE SAO LUIS - SECRETARIA MUNICI DE SEGURANCA C/ CIDADANIA - SEMUSC RESERVA",
                "P M DE SAO LUIS - SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "P M DE SAO LUIS - SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "P M DE SAO LUIS - SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC RESERVA",
                "P M DE SAO LUIS - SEC MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC 2026",
                "OUTRO CLIENTE",
            ],
            "ID_PREFEITURA": [287, 290, 290, 411, 411, 500],
            "PREFEITURA": [
                "PREFEITURA MUNICIPAL DE SAO LUIS",
                "PREFEITURA MUNICIPAL DE SÃO LUÍS",
                "PREFEITURA MUNICIPAL DE SÃO LUIS - MA 2026",
                "PREFEITURA MUNICIPAL DE SÃO LUIS 2026",
                "PREFEITURA MUNICIPAL DE SÃO LUIS",
                "PREFEITURA MUNICIPAL DE OUTRA",
            ],
            "ID_SECRETARIA": [1197, 1249, 1249, 1573, 1573, 600],
            "SECRETARIA": [
                "SECRETARIA MUNICIAPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC",
                "SECRETARIA MUNICIPAL DE SEGURANCA COM CIDADANIA - SEMUSC 2026",
                "OUTRA SECRETARIA",
            ],
        })

        obj = MigracaoClientes.__new__(MigracaoClientes)
        resultado = obj._unificar_sao_luis(df)

        semusc = resultado.iloc[:5]
        self.assertTrue((semusc["ID_PREFEITURA"] == SAO_LUIS_CONFIG["ID_PREF_ALVO"]).all())
        self.assertTrue((semusc["PREFEITURA"] == SAO_LUIS_CONFIG["NOME_PREF_ALVO"]).all())
        self.assertTrue((semusc["ID_SECRETARIA"] == 1197).all())
        self.assertTrue((semusc["SECRETARIA"] == "SECRETARIA MUNICIPAL DE SEGURANÇA COM CIDADANIA - SEMUSC").all())

        outro = resultado.iloc[5]
        self.assertEqual(outro["ID_PREFEITURA"], 500)
        self.assertEqual(outro["ID_SECRETARIA"], 600)

    def test_ipam_separa_raiz_base_da_raiz_2026(self):
        df = pd.DataFrame({
            "id_clean": [4465, 4467, 11791, 11932, 11933, 12070],
            "CLIENTE": [
                "P M DE SAO LUIS -INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM",
                "P M DE SAO LUIS -INSTITUTO DE PREVIDENCIA E ASSISTEN DO MUNICIPIO - IPAM/RESERVA",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO DE SÃO LUIS-IPAM",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO SÃO LUIS- IPAM 2026",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM 2026",
                "INSTITUTO DE PREVIDÊNCIA E ASSISTÊNCIA DO MUNICÍPIO - IPAM - CONTRATO Nº 003/2026/IPAM",
            ],
            "ID_PREFEITURA": [287, 287, 290, 411, 409, 409],
            "PREFEITURA": [
                "PREFEITURA MUNICIPAL DE SAO LUIS",
                "PREFEITURA MUNICIPAL DE SAO LUIS",
                "PREFEITURA MUNICIPAL DE SÃO LUIS",
                "PREFEITURA MUNICIPAL DE SÃO LUIS - MA 2026",
                "PREFEITURA MUNICIPAL DE SÃO LUIS 2026",
                "PREFEITURA MUNICIPAL DE SÃO LUIS 2026",
            ],
            "ID_SECRETARIA": [1194, 1194, 1584, 1580, 1582, 1659],
            "SECRETARIA": [
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM 2026",
                "INSTITUTO DE PREVIDENCIA E ASSISTENCIA DO MUNICIPIO - IPAM 2026",
                "INSTITUTO DE PREVIDÊNCIA E ASSISTÊNCIA DO MUNICÍPIO - IPAM - CONTRATO Nº 003/2026/IPAM",
            ],
        })

        obj = MigracaoClientes.__new__(MigracaoClientes)
        resultado = obj._unificar_sao_luis(df)

        base = resultado.iloc[:3]
        self.assertTrue((base["ID_PREFEITURA"] == SAO_LUIS_CONFIG["ID_PREF_ALVO"]).all())
        self.assertTrue((base["PREFEITURA"] == SAO_LUIS_CONFIG["NOME_PREF_ALVO"]).all())
        self.assertTrue((base["ID_SECRETARIA"] == 1194).all())

        recadastro = resultado.iloc[3:5]
        self.assertTrue(
            (recadastro["ID_PREFEITURA"] == SAO_LUIS_CONFIG["ID_PREF_ALVO_2026"]).all()
        )
        self.assertTrue(
            (recadastro["PREFEITURA"] == SAO_LUIS_CONFIG["NOME_PREF_ALVO_2026"]).all()
        )
        self.assertTrue((recadastro["ID_SECRETARIA"] == 1580).all())

        # O IPAM do contrato 003/2026 não se junta aos demais: mantém a
        # secretaria própria sob a prefeitura 2026.
        contrato = resultado.iloc[5]
        self.assertEqual(contrato["ID_PREFEITURA"], SAO_LUIS_CONFIG["ID_PREF_ALVO_2026"])
        self.assertEqual(contrato["ID_SECRETARIA"], 1659)
        self.assertIn("CONTRATO", contrato["SECRETARIA"])

    def test_prefeituras_duplicadas_fundem_em_duas_raizes(self):
        df = pd.DataFrame({
            "id_clean": [9001, 9002, 9003, 9004],
            "CLIENTE": ["CLIENTE A", "CLIENTE B", "CLIENTE C", "CLIENTE D"],
            "ID_PREFEITURA": [290, 409, 412, 287],
            "PREFEITURA": [
                "PREFEITURA MUNICIPAL DE SÃO LUIS",
                "PREFEITURA MUNICIPAL DE SÃO LUIS 2026",
                "PREFEITURA MUNICIPAL DE SÃO LUIS 2026",
                "PREFEITURA MUNICIPAL DE SAO LUIS",
            ],
            "ID_SECRETARIA": [1901, 1902, 1903, 1904],
            "SECRETARIA": [
                "SECRETARIA BASE X",
                "SECRETARIA 2026 Y",
                "SECRETARIA 2026 Z",
                "SECRETARIA BASE W",
            ],
        })

        obj = MigracaoClientes.__new__(MigracaoClientes)
        resultado = obj._unificar_sao_luis(df)

        self.assertEqual(
            resultado["ID_PREFEITURA"].tolist(),
            [SAO_LUIS_CONFIG["ID_PREF_ALVO"],
             SAO_LUIS_CONFIG["ID_PREF_ALVO_2026"],
             SAO_LUIS_CONFIG["ID_PREF_ALVO_2026"],
             SAO_LUIS_CONFIG["ID_PREF_ALVO"]],
        )
        self.assertEqual(
            resultado["PREFEITURA"].tolist(),
            [SAO_LUIS_CONFIG["NOME_PREF_ALVO"],
             SAO_LUIS_CONFIG["NOME_PREF_ALVO_2026"],
             SAO_LUIS_CONFIG["NOME_PREF_ALVO_2026"],
             SAO_LUIS_CONFIG["NOME_PREF_ALVO"]],
        )
        # As secretarias não mapeadas permanecem como estão.
        self.assertEqual(resultado["ID_SECRETARIA"].tolist(), [1901, 1902, 1903, 1904])


if __name__ == "__main__":
    unittest.main()

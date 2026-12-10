import unittest

from movimentos.migracao_requisicoes_2026 import numeros_do_details


class NumerosDoDetailsTests(unittest.TestCase):
    def test_marca_vazia_sem_req(self):
        self.assertEqual(
            numeros_do_details("Migração REQUISIÇÃO 2026.csv | Ofício: 76/2026"),
            set())

    def test_numero_unico(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 5: sem status"),
            {"5"})

    def test_multiplos_numeros_no_mesmo_cabecalho(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 461: Separado / "
                "462: Parcial | Ofício: 282/2026"),
            {"461", "462"})

    def test_nao_confunde_numero_de_oficio(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 4: sem status | "
                "Ofício: 76/2026 | Obs: protocolo 99: ok"),
            {"4"})


if __name__ == "__main__":
    unittest.main()
